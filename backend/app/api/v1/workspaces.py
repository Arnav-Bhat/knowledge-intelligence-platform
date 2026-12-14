"""Administrative workspace management and provisioning endpoints."""

from __future__ import annotations

import json
from io import BytesIO
from ipaddress import ip_address
from threading import Lock
from time import time
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.core.config import Settings, get_settings
from app.core.demo import demo_ip, demo_limit, reserve_demo
from app.core.exceptions import AppException
from app.core.workspace import extract_bearer_token, get_workspace_id, require_admin_key
from app.core.workspace_registry import (
    BROWSER_COOKIE,
    BROWSER_SESSION_TTL,
    WorkspaceRegistry,
    get_workspace_registry,
)
from app.services.documents.jobs import BatchUpload, IngestionJobs, get_ingestion_jobs

router = APIRouter(prefix="/workspaces", tags=["workspaces"])
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
_LOCAL_DEV_PORTS = {8000, 5173}
_demo_launch = Lock()
_DEMO_FILES = (
    (
        "harbor-pilot.txt",
        "text/plain",
        "Harbor Transit Lab ran a fictional electric shuttle pilot. The Harbor "
        "route carried 160 passengers in June, compared with 120 in April. The "
        "main constraint was a single depot charger. The team recommended "
        "staggering departures until a second charger was installed.",
    ),
    (
        "hill-route-review.txt",
        "text/plain",
        "Hill Transit Lab reviewed a fictional shuttle route. Hill picked up "
        "140 passengers in June, compared with 100 in April. The route had two "
        "chargers. Its main constraint was a steep intersection, so the team "
        "recommended a revised stopping location.",
    ),
    (
        "shuttle-ridership.csv",
        "text/csv",
        "Month,Route,Passengers\nApril,Harbor,120\nMay,Harbor,145\nJune,Harbor,160\nApril,Hill,100\nMay,Hill,110\nJune,Hill,140\n",
    ),
)


class WorkspaceProvisionRequest(BaseModel):
    """Payload for provisioning a new tenant workspace."""

    name: str = Field(..., min_length=1, max_length=128, description="Workspace name")
    workspace_id: str | None = Field(
        default=None,
        description=(
            "Optional explicit workspace identifier (8-128 chars [A-Za-z0-9_-])"
        ),
    )


class WorkspaceProvisionResponse(BaseModel):
    """Response containing provisioned workspace metadata and secret token."""

    workspace_id: str
    name: str
    token: str = Field(
        ...,
        description=(
            "Secret bearer access token. Save this securely; it is shown only once."
        ),
    )
    created_at: str
    message: str = (
        "Workspace provisioned successfully. Store the access token securely."
    )


class WorkspaceItem(BaseModel):
    """Metadata for a registered tenant workspace."""

    workspace_id: str
    name: str
    created_at: str
    revoked_at: str | None = None
    is_active: bool
    demo_expires_at: int | None = None


class WorkspaceRenameRequest(BaseModel):
    name: str = Field(min_length=1, max_length=128, pattern=r"\S")


class WorkspaceRevokeResponse(BaseModel):
    """Response returned upon workspace revocation."""

    workspace_id: str
    revoked: bool
    message: str


def _grant_browser(
    request: Request,
    response: Response,
    registry: WorkspaceRegistry,
    workspace_id: str,
    settings: Settings,
) -> None:
    token = registry.grant_browser(workspace_id, request.cookies.get(BROWSER_COOKIE))
    response.set_cookie(
        BROWSER_COOKIE,
        token,
        max_age=BROWSER_SESSION_TTL,
        httponly=True,
        samesite="strict",
        secure=settings.deployment_profile == "cloud",
        path="/api/v1",
    )


def _require_workspace_credential(
    request: Request, registry: WorkspaceRegistry, workspace_id: str
) -> None:
    token = request.headers.get("X-KIP-Workspace-Token") or extract_bearer_token(
        request.headers.get("Authorization")
    )
    if token:
        valid = registry.verify_token(workspace_id, token)
    else:
        valid = any(
            workspace["workspace_id"] == workspace_id
            for workspace in registry.browser_workspaces(
                request.cookies.get(BROWSER_COOKIE)
            )
        )
    if not valid:
        raise AppException(
            "Reconnect with a valid workspace access token.",
            code="workspace_credentials_invalid",
            status_code=403,
        )


@router.get("/session", response_model=list[WorkspaceItem])
def browser_workspaces(
    request: Request,
    response: Response,
    registry: Annotated[WorkspaceRegistry, Depends(get_workspace_registry)],
    settings: Annotated[Settings, Depends(get_settings)],
):
    response.headers["Cache-Control"] = "no-store"
    workspaces = registry.browser_workspaces(request.cookies.get(BROWSER_COOKIE))
    return [
        ws
        for ws in workspaces
        if settings.public_demo_enabled or ws["demo_expires_at"] is None
    ]


@router.post("/demo", response_model=WorkspaceItem)
def launch_demo(
    request: Request,
    response: Response,
    settings: Annotated[Settings, Depends(get_settings)],
    registry: Annotated[WorkspaceRegistry, Depends(get_workspace_registry)],
    jobs: Annotated[IngestionJobs, Depends(get_ingestion_jobs)],
    include_samples: bool = False,
) -> WorkspaceItem:
    if not settings.public_demo_enabled:
        raise HTTPException(status_code=404, detail="Public access is unavailable.")
    if request.headers.get("origin") != settings.public_demo_origin:
        raise HTTPException(status_code=403, detail="Launch KIP from its website.")
    ip = demo_ip(request, settings)
    reserve_demo(
        registry, [("launch-requests", 60, 48, 1), (f"launch-request:{ip}", 60, 12, 1)]
    )
    response.headers["Cache-Control"] = "no-store"
    if not _demo_launch.acquire(blocking=False):
        raise demo_limit(2)
    try:
        known = registry.browser_workspaces(request.cookies.get(BROWSER_COOKIE))
        if existing := next((ws for ws in known if ws["demo_expires_at"]), None):
            expires = registry.renew_demo(
                existing["workspace_id"], settings.demo_ttl_minutes * 60
            )
            if expires is not None:
                return WorkspaceItem(**{**existing, "demo_expires_at": expires})
        now = int(time())
        with registry.conversation_connection() as db:
            count = db.execute(
                "SELECT COUNT(*) FROM demo_workspaces WHERE expires_at > ?", (now,)
            ).fetchone()[0]
        if count >= settings.demo_max_workspaces:
            raise demo_limit(60)
        reserve_demo(
            registry,
            [
                (f"launch:{ip}", 3600, settings.demo_launches_per_ip_hour, 1),
                ("launch:global", 3600, settings.demo_launches_per_hour, 1),
            ],
        )
        expires_at = now + settings.demo_ttl_minutes * 60
        workspace, _ = registry.create_workspace(
            "My workspace", demo_expires_at=expires_at
        )
        workspace_id = workspace["workspace_id"]
        try:
            if include_samples:
                jobs.submit(
                    workspace_id,
                    [
                        BatchUpload(name, media, BytesIO(data.encode()))
                        for name, media, data in _DEMO_FILES
                    ],
                )
        except Exception:
            registry.revoke_workspace(workspace_id)
            raise
        _grant_browser(request, response, registry, workspace_id, settings)
        return WorkspaceItem(**workspace, demo_expires_at=expires_at)
    finally:
        _demo_launch.release()


@router.post("/session", response_model=WorkspaceItem)
def connect_browser(
    request: Request,
    response: Response,
    workspace_id: Annotated[str, Depends(get_workspace_id)],
    registry: Annotated[WorkspaceRegistry, Depends(get_workspace_registry)],
    settings: Annotated[Settings, Depends(get_settings)],
):
    if not settings.workspace_auth_enforce:
        _require_workspace_credential(request, registry, workspace_id)
    workspace = registry.get_workspace(workspace_id)
    if not workspace or not workspace["is_active"]:
        raise AppException(
            "This workspace is unavailable.",
            code="workspace_credentials_invalid",
            status_code=403,
        )
    _grant_browser(request, response, registry, workspace_id, settings)
    return {**workspace, "demo_expires_at": registry.demo_expiry(workspace_id)}


@router.delete("/session", status_code=204)
def disconnect_browser(
    request: Request,
    workspace_id: Annotated[str, Depends(get_workspace_id)],
    registry: Annotated[WorkspaceRegistry, Depends(get_workspace_registry)],
) -> None:
    registry.disconnect_browser(workspace_id, request.cookies.get(BROWSER_COOKIE))


@router.patch("/session", response_model=WorkspaceItem)
def rename_workspace(
    payload: WorkspaceRenameRequest,
    request: Request,
    workspace_id: Annotated[str, Depends(get_workspace_id)],
    registry: Annotated[WorkspaceRegistry, Depends(get_workspace_registry)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict:
    if not settings.workspace_auth_enforce:
        _require_workspace_credential(request, registry, workspace_id)
    current = registry.rename_workspace(workspace_id, payload.name.strip())
    if current is None:
        raise AppException("This workspace is unavailable.", status_code=404)
    return {**current, "demo_expires_at": registry.demo_expiry(workspace_id)}


@router.post("/recovery")
def export_recovery(
    request: Request,
    response: Response,
    workspace_id: Annotated[str, Depends(get_workspace_id)],
    registry: Annotated[WorkspaceRegistry, Depends(get_workspace_registry)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, str]:
    if not settings.workspace_auth_enforce:
        _require_workspace_credential(request, registry, workspace_id)
    workspace = registry.get_workspace(workspace_id)
    if not workspace or not workspace["is_active"]:
        raise AppException("This workspace is unavailable.", status_code=404)
    response.headers["Cache-Control"] = "no-store"
    return {
        "workspace_id": workspace_id,
        "name": workspace["name"],
        "token": registry.create_recovery_token(workspace_id),
    }


HistoryKind = Literal["chat", "agent"]


@router.get("/history/{kind}")
def get_history(
    kind: HistoryKind,
    workspace_id: Annotated[str, Depends(get_workspace_id)],
    registry: Annotated[WorkspaceRegistry, Depends(get_workspace_registry)],
):
    return registry.list_history(workspace_id, kind)


@router.put("/history/{kind}/{entry_id}", status_code=204)
def put_history(
    kind: HistoryKind,
    entry_id: str,
    payload: dict,
    workspace_id: Annotated[str, Depends(get_workspace_id)],
    registry: Annotated[WorkspaceRegistry, Depends(get_workspace_registry)],
) -> None:
    if (
        not entry_id.isascii()
        or not entry_id.replace("-", "").isalnum()
        or len(entry_id) > 80
    ):
        raise AppException("Invalid history entry identifier.", status_code=400)
    if len(json.dumps(payload, ensure_ascii=False).encode()) > 384 * 1024:
        raise AppException("The history entry is too large to retain.", status_code=413)
    registry.save_history(workspace_id, entry_id, kind, payload)


@router.post("", response_model=WorkspaceProvisionResponse)
def provision_workspace(
    payload: WorkspaceProvisionRequest,
    _admin_key: Annotated[str, Depends(require_admin_key)],
    registry: Annotated[WorkspaceRegistry, Depends(get_workspace_registry)],
) -> WorkspaceProvisionResponse:
    """Provision a new workspace and generate its secret bearer token.

    Requires administrative authentication via X-KIP-Admin-Key.
    """
    try:
        metadata, secret_token = registry.create_workspace(
            name=payload.name,
            workspace_id=payload.workspace_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return WorkspaceProvisionResponse(
        workspace_id=metadata["workspace_id"],
        name=metadata["name"],
        token=secret_token,
        created_at=metadata["created_at"],
    )


@router.post("/local", response_model=WorkspaceProvisionResponse)
def provision_local_workspace(
    payload: WorkspaceProvisionRequest,
    request: Request,
    response: Response,
    settings: Annotated[Settings, Depends(get_settings)],
    registry: Annotated[WorkspaceRegistry, Depends(get_workspace_registry)],
) -> WorkspaceProvisionResponse:
    """One-click workspace provisioning for explicitly enabled loopback local dev."""
    if settings.deployment_profile == "cloud" or not settings.allow_local_provisioning:
        raise HTTPException(
            status_code=403,
            detail="Local workspace provisioning is disabled.",
        )
    try:
        loopback = (
            request.client is not None and ip_address(request.client.host).is_loopback
        )
        host = urlsplit(f"//{request.headers.get('host', '')}")
        origin = request.headers.get("origin")
        source = urlsplit(origin) if origin else None
        trusted_origin = source is None or (
            source.scheme in {"http", "https"}
            and source.hostname in _LOCAL_HOSTS
            and source.port in _LOCAL_DEV_PORTS | {host.port}
            and not any(
                (
                    source.username,
                    source.password,
                    source.path,
                    source.query,
                    source.fragment,
                )
            )
        )
        trusted_host = host.hostname in _LOCAL_HOSTS and not any(
            (host.username, host.password, host.path, host.query, host.fragment)
        )
    except ValueError:
        loopback = trusted_host = trusted_origin = False
    if not (loopback and trusted_host and trusted_origin):
        raise HTTPException(
            status_code=403,
            detail="Open KIP on localhost to create a local workspace.",
        )
    try:
        metadata, secret_token = registry.create_workspace(
            name=payload.name,
            workspace_id=None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    _grant_browser(request, response, registry, metadata["workspace_id"], settings)
    return WorkspaceProvisionResponse(
        workspace_id=metadata["workspace_id"],
        name=metadata["name"],
        token=secret_token,
        created_at=metadata["created_at"],
    )


@router.get("", response_model=list[WorkspaceItem])
def list_workspaces(
    _admin_key: Annotated[str, Depends(require_admin_key)],
    registry: Annotated[WorkspaceRegistry, Depends(get_workspace_registry)],
) -> list[WorkspaceItem]:
    """List all registered workspaces.

    Requires administrative authentication via X-KIP-Admin-Key.
    Secret tokens are never returned.
    """
    workspaces = registry.list_workspaces()
    return [WorkspaceItem(**ws) for ws in workspaces]


@router.post("/{workspace_id}/revoke", response_model=WorkspaceRevokeResponse)
def revoke_workspace(
    workspace_id: str,
    _admin_key: Annotated[str, Depends(require_admin_key)],
    registry: Annotated[WorkspaceRegistry, Depends(get_workspace_registry)],
) -> WorkspaceRevokeResponse:
    """Revoke credentials for a workspace and deactivate access.

    Requires administrative authentication via X-KIP-Admin-Key.
    """
    revoked = registry.revoke_workspace(workspace_id)
    if not revoked:
        raise HTTPException(
            status_code=404,
            detail=f"Active workspace '{workspace_id}' not found.",
        )

    return WorkspaceRevokeResponse(
        workspace_id=workspace_id,
        revoked=True,
        message=f"Workspace '{workspace_id}' has been revoked successfully.",
    )
