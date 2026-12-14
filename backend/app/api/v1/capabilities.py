"""Public, non-sensitive backend capabilities endpoint."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.core.config import Settings, get_capacity_profile, get_settings

router = APIRouter(tags=["capabilities"])


class CapabilitiesResponse(BaseModel):
    app_name: str
    app_version: str
    deployment_profile: str
    max_upload_bytes: int
    max_workspace_bytes: int
    local_provisioning_enabled: bool
    max_documents_per_workspace: int
    max_chunks_per_workspace: int
    supported_formats: list[str]
    llm_provider: str
    llm_model: str
    embedding_provider: str
    embedding_model: str
    embedding_dimensions: int
    embedding_quota: dict[str, int]
    workspace_auth_enforced: bool
    workspace_rename_enabled: bool = True
    public_demo_enabled: bool = False
    demo_max_upload_bytes: int | None = None


@router.get("/capabilities", response_model=CapabilitiesResponse)
def get_capabilities(
    settings: Annotated[Settings, Depends(get_settings)],
) -> CapabilitiesResponse:
    """Return safe, non-sensitive backend capabilities for frontend discovery."""
    cap = get_capacity_profile(settings)
    return CapabilitiesResponse(
        app_name=settings.app_name,
        app_version=settings.app_version,
        deployment_profile=cap.name,
        max_upload_bytes=cap.max_upload_bytes,
        max_workspace_bytes=cap.max_workspace_bytes,
        local_provisioning_enabled=cap.name in {"local", "local_extended"}
        and settings.allow_local_provisioning,
        max_documents_per_workspace=cap.max_documents,
        max_chunks_per_workspace=cap.max_chunks,
        supported_formats=[
            "txt",
            "md",
            "markdown",
            "pdf",
            "docx",
            "csv",
            "tsv",
            "xlsx",
            "pptx",
            "json",
        ],
        llm_provider=settings.llm_provider,
        llm_model=settings.llm_model,
        embedding_provider=settings.embedding_provider,
        embedding_model=settings.embedding_model,
        embedding_dimensions=settings.embedding_dimensions,
        embedding_quota={
            "requests_per_minute": settings.embedding_requests_per_minute,
            "tokens_per_minute": settings.embedding_tokens_per_minute,
            "requests_per_day": settings.embedding_requests_per_day,
            "concurrency": settings.embedding_concurrency,
        },
        workspace_auth_enforced=settings.workspace_auth_enforce,
        public_demo_enabled=settings.public_demo_enabled,
        demo_max_upload_bytes=settings.demo_max_upload_bytes
        if settings.public_demo_enabled
        else None,
    )
