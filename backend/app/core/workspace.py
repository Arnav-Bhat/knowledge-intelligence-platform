"""Workspace validation, authorization, and FastAPI dependencies."""

from __future__ import annotations

import hmac
import re
from time import time
from typing import Annotated

from fastapi import Cookie, Depends, Header, HTTPException

from app.core.config import Settings, get_settings
from app.core.demo import demo_expired
from app.core.exceptions import AppException
from app.core.workspace_registry import (
    BROWSER_COOKIE,
    WorkspaceRegistry,
    get_workspace_registry,
)

# Workspace identifier: 8 to 128 chars, alphanumeric plus - and _
_WORKSPACE_ID_REGEX = re.compile(r"^[A-Za-z0-9_-]{8,128}$")


def validate_workspace_id(workspace_id: str | None) -> str:
    """Validate that workspace_id is provided, non-empty, and valid format.

    Rejects missing, empty, or malformed workspace identifiers.
    """
    if not workspace_id or not workspace_id.strip():
        raise HTTPException(
            status_code=400,
            detail="X-KIP-Workspace-ID header is required and cannot be empty.",
        )

    clean_id = workspace_id.strip()
    if not _WORKSPACE_ID_REGEX.match(clean_id):
        raise HTTPException(
            status_code=400,
            detail=(
                "Invalid X-KIP-Workspace-ID format. Workspace identifier must be "
                "between 8 and 128 characters containing only alphanumeric "
                "characters, hyphens, or underscores."
            ),
        )

    return clean_id


def extract_bearer_token(auth_header: str | None) -> str | None:
    """Extract token string from Authorization: Bearer <token> header."""
    if not auth_header:
        return None
    parts = auth_header.strip().split(None, 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1].strip()
    return None


def workspace_session_authorized(
    registry: WorkspaceRegistry,
    workspace_id: str,
    token: str | None,
    browser_session: str | None,
) -> bool:
    if token and token.strip():
        return registry.verify_token(workspace_id, token)
    return any(
        workspace["workspace_id"] == workspace_id
        for workspace in registry.browser_workspaces(browser_session)
    )


def get_workspace_id(
    settings: Annotated[Settings, Depends(get_settings)],
    registry: Annotated[WorkspaceRegistry, Depends(get_workspace_registry)],
    x_kip_workspace_id: Annotated[
        str | None,
        Header(
            alias="X-KIP-Workspace-ID",
            description="Public identifier for the tenant workspace.",
        ),
    ] = None,
    x_kip_workspace_token: Annotated[
        str | None,
        Header(
            alias="X-KIP-Workspace-Token",
            description="Secret bearer access token for the tenant workspace.",
        ),
    ] = None,
    authorization: Annotated[
        str | None,
        Header(
            alias="Authorization",
            description="Bearer access token for workspace authentication.",
        ),
    ] = None,
    browser_session: Annotated[str | None, Cookie(alias=BROWSER_COOKIE)] = None,
) -> str:
    """FastAPI dependency validating workspace identity and bearer authorization."""
    clean_id = validate_workspace_id(x_kip_workspace_id)
    active_settings = settings or get_settings()
    token = x_kip_workspace_token or extract_bearer_token(authorization)
    expires = registry.demo_expiry(clean_id)
    if expires is not None:
        if not active_settings.public_demo_enabled or expires <= time():
            raise demo_expired()
        if workspace_session_authorized(registry, clean_id, token, browser_session):
            return clean_id
        raise demo_expired()
    if clean_id.startswith("demo_") and registry.get_workspace(clean_id) is None:
        raise demo_expired()

    if not active_settings.workspace_auth_enforce:
        return clean_id

    if not token or not token.strip():
        if browser_session and any(
            ws["workspace_id"] == clean_id
            for ws in registry.browser_workspaces(browser_session)
        ):
            return clean_id
        raise AppException(
            status_code=401,
            code="workspace_credentials_missing",
            message="Reconnect with a workspace access token.",
        )

    active_registry = registry or get_workspace_registry()
    is_valid = active_registry.verify_token(clean_id, token)
    if not is_valid:
        raise AppException(
            status_code=403,
            code="workspace_credentials_invalid",
            message=(
                "Workspace credentials are invalid or revoked. "
                "Check your recovery file or access token."
            ),
        )

    return clean_id


def require_admin_key(
    settings: Annotated[Settings, Depends(get_settings)],
    x_kip_admin_key: Annotated[
        str | None,
        Header(
            alias="X-KIP-Admin-Key",
            description="Administrative secret key for system management.",
        ),
    ] = None,
    authorization: Annotated[
        str | None,
        Header(
            alias="Authorization",
            description="Bearer administrative key.",
        ),
    ] = None,
) -> str:
    """FastAPI dependency requiring valid administrative authorization."""
    active_settings = settings or get_settings()
    if not active_settings.admin_api_key or not active_settings.admin_api_key.strip():
        raise HTTPException(
            status_code=403,
            detail="Administrative access is unconfigured on this server.",
        )

    admin_key = x_kip_admin_key
    if not admin_key and authorization:
        admin_key = extract_bearer_token(authorization)

    if not admin_key or not hmac.compare_digest(
        admin_key.strip(), active_settings.admin_api_key.strip()
    ):
        raise HTTPException(
            status_code=403,
            detail="Forbidden: Invalid or missing administrative credentials.",
        )

    return admin_key
