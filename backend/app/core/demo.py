"""Admission, request scope and provider budgets for disposable demos."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from functools import lru_cache
from ipaddress import ip_address, ip_network
from threading import BoundedSemaphore
from time import time

from fastapi import Request

from app.core.config import CapacityProfile, Settings
from app.core.exceptions import AppException
from app.core.workspace_registry import WorkspaceRegistry, hash_token

DEMO_FORMATS = ("txt", "md", "csv")
DEMO_CLEANUP_GRACE = 180


@dataclass(frozen=True)
class DemoSession:
    workspace_id: str
    expires_at: int
    registry: WorkspaceRegistry
    settings: Settings


active_demo: ContextVar[DemoSession | None] = ContextVar("active_demo", default=None)


def is_demo_quota_error(error: Exception) -> bool:
    return (
        active_demo.get() is not None
        and isinstance(error, AppException)
        and error.status_code == 429
    )


def demo_ip(request: Request, settings: Settings) -> str:
    # Render Free exposes only its managed edge. X-Forwarded-For is caller-editable.
    peer = request.client.host if request.client else ""
    raw = (
        request.headers.get("cf-connecting-ip", "")
        if settings.public_demo_render_edge
        else peer
    )
    try:
        addr = ip_address(raw)
        if addr.version == 6 and addr.ipv4_mapped:
            return hash_token(str(addr.ipv4_mapped))
        network = ip_network(f"{addr}/64", strict=False) if addr.version == 6 else addr
        return hash_token(str(network))
    except ValueError:
        return "unknown"


def demo_expired() -> AppException:
    return AppException(
        "This demo expired or was reset. Launch a fresh demo to continue.",
        code="demo_expired",
        status_code=401,
    )


def demo_limit(
    seconds: int,
    message: str = "The public demo limit has been reached. Try again later.",
) -> AppException:
    return AppException(
        message,
        code="demo_limit_reached",
        status_code=429,
        retry_after_seconds=seconds,
    )


def reserve_demo(
    registry: WorkspaceRegistry,
    limits: list[tuple[str, int, int, int]],
    *,
    quota_message: str | None = None,
) -> None:
    now = int(time())
    with registry.conversation_connection() as db:
        db.execute("BEGIN IMMEDIATE")
        for scope, window, maximum, units in limits:
            end = now - now % window + window
            updated = db.execute(
                """INSERT INTO demo_limits(scope, expires_at, used) VALUES (?, ?, ?)
                   ON CONFLICT(scope, expires_at) DO UPDATE SET used=used+excluded.used
                   WHERE used+excluded.used <= ?""",
                (scope, end, units, maximum),
            )
            if units > maximum or not updated.rowcount:
                if quota_message:
                    raise demo_limit(end - now, quota_message)
                raise demo_limit(end - now)


def guest_capacity(capacity: CapacityProfile, settings: Settings) -> CapacityProfile:
    return replace(
        capacity,
        name="demo",
        max_upload_bytes=min(capacity.max_upload_bytes, settings.demo_max_upload_bytes),
        max_workspace_bytes=min(
            capacity.max_workspace_bytes, settings.demo_max_workspace_bytes
        ),
        max_documents=min(capacity.max_documents, settings.demo_max_documents),
        max_chunks=min(capacity.max_chunks, settings.demo_max_chunks),
        max_batch_files=min(capacity.max_batch_files, 3),
        max_pending_jobs=min(capacity.max_pending_jobs, settings.demo_max_documents),
        max_temporary_bytes=min(
            capacity.max_temporary_bytes, settings.demo_max_upload_bytes * 3
        ),
        max_extracted_bytes=min(
            capacity.max_extracted_bytes, settings.demo_max_upload_bytes * 4
        ),
        max_checkpoint_bytes=min(capacity.max_checkpoint_bytes, 4 * 1024 * 1024),
    )


@lru_cache(maxsize=2)
def _generation_slots(limit: int) -> BoundedSemaphore:
    return BoundedSemaphore(limit)


@contextmanager
def demo_provider_call(kind: str, *, embedding_tokens: int = 0):
    demo = active_demo.get()
    if demo is None:
        yield
        return
    if time() >= demo.expires_at or not demo.settings.public_demo_enabled:
        raise demo_expired()
    generation = kind == "generation"
    settings = demo.settings
    slot = (
        _generation_slots(settings.demo_generation_concurrency) if generation else None
    )
    if slot is not None and not slot.acquire(blocking=False):
        raise demo_limit(5, "The demo is answering another request. Try again shortly.")
    try:
        limits = [
            (
                "provider:" + kind,
                86400,
                settings.demo_generation_calls_per_day
                if generation
                else settings.demo_embedding_calls_per_day,
                1,
            )
        ]
        if generation:
            limits.append((f"generation:{demo.workspace_id}", 86400, 24, 1))
        else:
            limits.append(
                (
                    "provider:embedding-tokens",
                    86400,
                    settings.demo_embedding_tokens_per_day,
                    embedding_tokens,
                )
            )
        reserve_demo(
            demo.registry,
            limits,
            quota_message=(
                "The demo's AI quota is exhausted. "
                "Try again after the daily reset (00:00 UTC)."
            ),
        )
        yield
    finally:
        if slot is not None:
            slot.release()
