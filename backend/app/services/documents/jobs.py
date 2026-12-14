"""Bounded local ingestion worker and workspace job commands."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from random import uniform
from threading import Event, Lock, Thread
from time import time
from typing import BinaryIO
from uuid import uuid4

from pydantic import TypeAdapter

from app.core.config import (
    CapacityProfile,
    Settings,
    get_capacity_profile,
    get_settings,
)
from app.core.demo import (
    DEMO_CLEANUP_GRACE,
    DEMO_FORMATS,
    DemoSession,
    active_demo,
    guest_capacity,
)
from app.core.exceptions import (
    AppException,
    DocumentValidationError,
    EmbeddingRateLimitError,
)
from app.core.workspace_registry import get_workspace_registry
from app.services.analytics.cache import dataset_cache
from app.services.analytics.engine import StructuredDataEngine
from app.services.chunking.models import Chunk
from app.services.documents.job_registry import (
    LEASE_SECONDS,
    IngestionRegistry,
    LeaseReleased,
)
from app.services.documents.metadata_store import (
    DocumentMetadataStore,
    get_document_metadata_store,
)
from app.services.documents.models import Document
from app.services.documents.service import DocumentIngestionService
from app.services.documents.storage import LocalDocumentStorage, get_document_storage
from app.services.documents.validation import normalize_filename
from app.services.embeddings.models import Embedding
from app.services.indexing.service import DocumentIndexingService, get_indexing_service

logger = logging.getLogger(__name__)
_EMBED_BATCH = 16
_EMBEDDINGS = TypeAdapter(list[Embedding])
_DATASET_SUFFIXES = (".csv", ".tsv", ".xlsx")
_PERMANENT_PROVIDER_ERRORS = {
    "provider_authentication_failed",
    "provider_context_limit",
    "provider_invalid_request",
}
_QUOTA_MESSAGE = "Embedding quota is paused. Processing will resume automatically."


@dataclass
class BatchUpload:
    filename: str | None
    media_type: str | None
    stream: BinaryIO


class IngestionJobs:
    """Retain sources independently of providers and schedule recoverable work."""

    def __init__(
        self,
        settings: Settings,
        metadata: DocumentMetadataStore,
        storage: LocalDocumentStorage,
        *,
        clock: Callable[[], float] = time,
        indexer_factory: Callable[[], DocumentIndexingService] = get_indexing_service,
        ingestion_factory: Callable[[], DocumentIngestionService] | None = None,
    ) -> None:
        self._settings = settings
        self._registry = IngestionRegistry(metadata)
        self._storage = storage
        self._indexer = indexer_factory
        self._capacity = get_capacity_profile(settings)
        self._ingestion = ingestion_factory or (
            lambda: DocumentIngestionService(
                max_upload_bytes=self._capacity.max_upload_bytes
            )
        )
        self._clock = clock
        self._credentials: dict[str, tuple[str, float]] = {}
        self._credential_owner = uuid4().hex
        self._intake = Lock()
        self._wake = Event()
        self._stop = Event()
        self._thread: Thread | None = None
        self._next_demo_cleanup = 0.0

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = Thread(target=self._run, name="kip-ingestion", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
        with self._intake:
            self._credentials.clear()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                if (
                    self._settings.public_demo_origin
                    and self._clock() >= self._next_demo_cleanup
                ):
                    self._next_demo_cleanup = self._clock() + 60
                    self._cleanup_demos()
                if self.process_next():
                    continue
            except Exception:
                logger.warning(
                    "The ingestion scheduler will retry after an internal failure."
                )
            self._wake.wait(2)
            self._wake.clear()

    def _cleanup_demos(self) -> None:
        cutoff = int(self._clock()) - DEMO_CLEANUP_GRACE
        registry = get_workspace_registry()
        with registry.conversation_connection() as db:
            db.execute(
                "DELETE FROM demo_limits WHERE expires_at <= ?", (int(self._clock()),)
            )
            expired = db.execute(
                "SELECT workspace_id FROM demo_workspaces WHERE expires_at <= ?",
                (cutoff,),
            ).fetchall()
        for row in expired:
            workspace = row["workspace_id"]
            self._storage.purge_demo_workspace(workspace)
            with registry.conversation_connection() as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute(
                    "DELETE FROM ingestion_embedding_steps WHERE file_id IN "
                    "(SELECT id FROM ingestion_files WHERE workspace_id=?)",
                    (workspace,),
                )
                tables = {
                    item[0]
                    for item in db.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    )
                }
                for table in (
                    "ingestion_files",
                    "ingestion_batches",
                    "document_passages",
                    "document_outlines",
                    "staged_document_indexes",
                    "document_versions",
                    "documents",
                    "workspace_history",
                    "conversations",
                    "browser_grants",
                    "recovery_tokens",
                    "workspaces",
                ):
                    if table in tables:
                        db.execute(
                            f"DELETE FROM {table} WHERE workspace_id=?", (workspace,)
                        )  # noqa: S608 - fixed table names
        # The remote vector index can outlive a Render Free filesystem reset.
        self._indexer().purge_expired_demo_vectors(cutoff)

    def _demo_session(self, workspace: str) -> DemoSession | None:
        if not workspace.startswith("demo_"):
            return None
        registry = get_workspace_registry()
        expiry = registry.demo_expiry(workspace)
        return (
            DemoSession(workspace, expiry, registry, self._settings)
            if expiry is not None
            else None
        )

    def _workspace_capacity(self, demo: DemoSession | None) -> CapacityProfile:
        return (
            guest_capacity(self._capacity, self._settings) if demo else self._capacity
        )

    def submit(
        self,
        workspace: str,
        uploads: list[BatchUpload],
        *,
        ocr: bool = False,
        ocr_language: str = "eng",
        include_notes: bool = True,
    ) -> dict:
        demo = self._demo_session(workspace)
        capacity = self._workspace_capacity(demo)
        if demo:
            if (
                demo.expires_at <= self._clock()
                or not self._settings.public_demo_enabled
            ):
                raise AppException(
                    "Launch a fresh demo to upload files.",
                    code="demo_expired",
                    status_code=401,
                )
            if ocr or any(
                (upload.filename or "").lower().rsplit(".", 1)[-1] not in DEMO_FORMATS
                for upload in uploads
            ):
                raise DocumentValidationError(
                    "Demo uploads support TXT, MD and CSV files."
                )
        if not re.fullmatch(
            r"[a-z]{3}(?:_[a-zA-Z]{2,4})?(?:\+[a-z]{3}(?:_[a-zA-Z]{2,4})?){0,3}",
            ocr_language,
        ):
            raise DocumentValidationError("Use valid installed OCR language codes.")
        if not 0 < len(uploads) <= capacity.max_batch_files:
            raise DocumentValidationError(
                f"Select up to {capacity.max_batch_files} files per batch."
            )
        if not self._intake.acquire(blocking=False):
            raise AppException(
                "Batch intake is busy. Try again shortly.",
                status_code=429,
                code="uploads_busy",
            )
        retained = []
        remaining = capacity.max_temporary_bytes
        try:
            for upload in uploads:
                name = normalize_filename(upload.filename)
                file_id = uuid4().hex
                document_id, path, size = self._storage.retain_upload(
                    workspace,
                    name,
                    upload.stream,
                    version=f"job{file_id}",
                    max_bytes=min(capacity.max_upload_bytes, remaining),
                    free_disk_bytes=capacity.minimum_free_disk_bytes,
                )
                remaining -= size
                retained.append(
                    dict(
                        id=file_id,
                        document_id=document_id,
                        source_path=path,
                        filename=name,
                        media_type=upload.media_type,
                        size_bytes=size,
                    )
                )
            batch_id, duplicates = self._registry.admit(
                workspace,
                retained,
                ocr,
                capacity,
                self._clock(),
                ocr_language=ocr_language,
                include_notes=include_notes,
            )
        except Exception:
            for file in retained:
                self._remove(workspace, file)
            raise
        finally:
            self._intake.release()
        for file in duplicates:
            self._remove(workspace, file)
        self._wake.set()
        return self.get_batch(workspace, batch_id)

    def _remove(self, workspace: str, file) -> bool:
        values = (workspace, file["document_id"], file["filename"])
        options = {"file_path": file["source_path"]}
        return self._storage.delete_file(
            *values, **options
        ) or not self._storage.file_exists(
            *values,
            **options,
        )

    def get_batch(self, workspace: str, batch_id: str) -> dict:
        return self._registry.get_batch(workspace, batch_id)

    def list_batches(self, workspace: str, limit: int, offset: int) -> list[dict]:
        return self._registry.list_batches(workspace, limit, offset)

    def control(
        self, workspace: str, batch_id: str, action: str, ids: list[str]
    ) -> dict:
        self._registry.change_state(workspace, batch_id, action, ids, self._clock())
        if action in ("cancel", "discard"):
            self._registry.discard_cancelled(
                workspace, lambda row: self._remove(workspace, row)
            )
            with self._intake:
                for file in self.get_batch(workspace, batch_id)["files"]:
                    if file["state"] == "cancelled":
                        self._credentials.pop(file["id"], None)
                        dataset_cache.invalidate(workspace, file["document_id"])
        self._wake.set()
        return self.get_batch(workspace, batch_id)

    def supply_password(
        self, workspace: str, batch_id: str, file_id: str, password: str
    ) -> dict:
        with self._intake:
            now = self._clock()
            if not self._registry.credential_ready(
                workspace, batch_id, file_id, self._credential_owner, now
            ):
                raise AppException(
                    "This file is unavailable or is not waiting for a password.",
                    status_code=409,
                    code="password_not_requested",
                )
            self._credentials[file_id] = (password, now + LEASE_SECONDS)
        self._wake.set()
        return self.get_batch(workspace, batch_id)

    def get_dataset(self, workspace: str, document_id: str) -> dict | None:
        return self._registry.get_dataset(workspace, document_id)

    def datasets(self, workspace: str, limit: int, offset: int) -> list[dict]:
        datasets = self._registry.datasets(workspace, limit, offset)
        for dataset in datasets:
            dataset["analytics_ready"] = bool(dataset["analytics_ready"])
            dataset["semantic_ready"] = bool(dataset["semantic_ready"])
        return datasets

    def capacity(self, workspace: str) -> dict:
        total, free = self._storage.disk_usage()
        capacity = self._workspace_capacity(self._demo_session(workspace))
        return {
            **self._registry.capacity(workspace, capacity),
            "disk": {
                "total_bytes": total,
                "free_bytes": free,
                "reserved_free_bytes": capacity.minimum_free_disk_bytes,
            },
        }

    def cleanup(self, workspace: str) -> dict[str, int]:
        self._registry.discard_cancelled(
            workspace, lambda row: self._remove(workspace, row)
        )
        removed = self._storage.remove_abandoned_uploads(
            workspace, self._registry.tracked_sources(workspace)
        )
        return {
            "abandoned_uploads_removed": removed,
            "staged_indexes_removed": self._indexer().cleanup_stale_indexes(workspace),
        }

    def process_next(self) -> bool:
        owner = uuid4().hex
        now = self._clock()
        with self._intake:
            self._credentials = {
                key: item for key, item in self._credentials.items() if item[1] > now
            }
        job = self._registry.claim(owner, now, self._credential_owner)
        if job is None:
            return False
        stop_heartbeat = Event()

        def heartbeat() -> None:
            while not stop_heartbeat.wait(20):
                try:
                    self._registry.heartbeat(job["id"], owner, self._clock())
                except Exception:
                    logger.warning("Could not renew an ingestion lease.")

        demo = self._demo_session(job["workspace_id"])
        scope = active_demo.set(demo)
        lease = Thread(target=heartbeat, name="kip-ingestion-lease", daemon=True)
        lease.start()
        try:
            if demo and (
                demo.expires_at <= now or not self._settings.public_demo_enabled
            ):
                self._registry.update(job["id"], owner, now, state="cancelled")
            else:
                self._process(job, owner)
        except LeaseReleased:
            pass
        finally:
            active_demo.reset(scope)
            stop_heartbeat.set()
            lease.join()
            self._registry.release(job["id"], owner)
            self._registry.discard_cancelled(
                job["workspace_id"], lambda row: self._remove(job["workspace_id"], row)
            )
        return True

    def _process(self, job: dict, owner: str) -> None:
        file_id = job["id"]
        capacity = self._workspace_capacity(active_demo.get())
        workspace = job["workspace_id"]

        def update(**fields):
            self._registry.update(file_id, owner, self._clock(), **fields)

        provider = (
            f"{self._settings.embedding_provider}:{self._settings.embedding_model}"
        )
        try:
            if job["extracted"]:
                document = Document.model_validate_json(job["extracted"])
            else:
                update(state="parsing")
                with self._intake:
                    password, _ = self._credentials.pop(file_id, (None, 0))
                parser_options = {}
                if job["filename"].lower().endswith(".pdf"):
                    parser_options = dict(
                        password=password,
                        ocr=bool(job["ocr"]),
                        ocr_language=job["ocr_language"],
                        on_progress=lambda current, total: update(
                            pages_completed=current,
                            pages_total=total,
                        ),
                        is_cancelled=lambda: not self._registry.owned(file_id, owner),
                    )
                elif job["filename"].lower().endswith(".pptx"):
                    parser_options = {"include_notes": bool(job["include_notes"])}
                source_args = workspace, job["document_id"], job["filename"]
                with self._storage.open_file(
                    *source_args, file_path=job["source_path"]
                ) as raw:
                    document = self._ingestion().ingest_retained(
                        job["filename"],
                        raw,
                        job["media_type"],
                        job["document_id"],
                        **parser_options,
                    )
                extracted = document.model_dump_json()
                size = len(extracted.encode("utf-8"))
                if size > capacity.max_extracted_bytes:
                    raise DocumentValidationError(
                        "Extraction exceeds the processing storage limit."
                    )
                analytics_ready = (
                    document.filename.lower().endswith(_DATASET_SUFFIXES)
                    and document.metadata.get("completeness") != "none"
                )
                if analytics_ready:
                    try:
                        with self._storage.open_file(
                            *source_args, file_path=job["source_path"]
                        ) as raw:
                            StructuredDataEngine(
                                (workspace, document.id, document.id)
                            ).load_dataframe(raw, document.filename)
                    except AppException:
                        analytics_ready = False
                self._registry.store_extraction(
                    job,
                    owner,
                    extracted,
                    size,
                    analytics_ready,
                    document.media_type,
                    self._clock(),
                    capacity,
                )

            blocked_for = self._registry.quota_until(provider)
            if blocked_for > self._clock():
                update(
                    state="paused_by_quota",
                    next_attempt_at=blocked_for,
                    error_code="provider_rate_limited",
                    message=_QUOTA_MESSAGE,
                )
                return
            update(state="awaiting_embeddings")
            progress = self._embed_saved(job, owner, provider, document)
            result = self._indexer().index_retained_document(
                document,
                workspace,
                source_path=job["source_path"],
                source_size=job["size_bytes"],
                embed=progress,
                on_publish=lambda: update(state="indexing"),
                publish_lease=(file_id, owner),
            )
            self._registry.complete(
                job,
                owner,
                result.chunks_indexed,
                document.metadata.get("completeness") == "partial",
                self._clock(),
            )
        except LeaseReleased:
            raise
        except AppException as exc:
            now = self._clock()
            attempts = job["attempts"] + 1
            if exc.code in {"demo_expired", "demo_limit_reached"}:
                update(
                    state="cancelled"
                    if exc.code == "demo_expired"
                    else "failed_permanently",
                    error_code=exc.code,
                    message=exc.message,
                )
                return
            if isinstance(exc, EmbeddingRateLimitError) or exc.code in (
                "provider_rate_limited",
                "provider_daily_quota",
            ):
                retry_after = getattr(exc, "retry_after_seconds", None)
                fallback = (
                    6 * 3600
                    if exc.code == "provider_daily_quota"
                    else min(3600, 30 * 2 ** min(attempts, 6))
                )
                delay = (
                    retry_after
                    if retry_after is not None
                    else fallback * uniform(1, 1.2)
                )
                resume_at = now + max(1, delay)
                self._registry.pause_quota(provider, resume_at)
                update(
                    state="paused_by_quota",
                    next_attempt_at=resume_at,
                    attempts=attempts,
                    error_code=exc.code,
                    message=_QUOTA_MESSAGE,
                )
            elif exc.code == "pdf_password_required":
                update(
                    state="awaiting_authorized_password",
                    error_code=exc.code,
                    message=exc.message,
                )
            elif (
                exc.status_code >= 500
                and exc.code not in _PERMANENT_PROVIDER_ERRORS
                and attempts < 4
            ):
                update(
                    state="retry_scheduled",
                    next_attempt_at=now + 10 * 2**attempts * uniform(0.8, 1.2),
                    attempts=attempts,
                    error_code=exc.code,
                    message="Processing failed temporarily.",
                )
            else:
                update(
                    state="failed_permanently",
                    attempts=attempts,
                    error_code=exc.code,
                    message=exc.message
                    if exc.status_code < 500 or exc.code in _PERMANENT_PROVIDER_ERRORS
                    else "File processing could not be completed.",
                )
        except Exception:
            logger.warning("Unexpected failure while processing an ingestion file.")
            attempts = job["attempts"] + 1
            update(
                state="retry_scheduled" if attempts < 4 else "failed_permanently",
                next_attempt_at=self._clock() + 10 * 2**attempts * uniform(0.8, 1.2),
                attempts=attempts,
                error_code="ingestion_failed",
                message="File processing could not be completed.",
            )

    def _embed_saved(self, job: dict, owner: str, provider: str, document: Document):
        capacity = self._workspace_capacity(active_demo.get())

        def from_checkpoints(
            chunks: list[Chunk], embed: Callable[[list[Chunk]], list[Embedding]]
        ) -> list[Embedding]:
            self._registry.reserve_chunks(
                job, owner, len(chunks), self._clock(), capacity
            )
            key = (
                f"{provider}:{self._settings.embedding_dimensions}:"
                f"{self._settings.chunk_size}:{self._settings.chunk_overlap}:{document.ingested_at}"
            )
            checkpoints = self._registry.prepare_checkpoints(
                job, owner, key, self._clock()
            )
            embeddings = []
            for start in range(0, len(chunks), _EMBED_BATCH):
                if not self._registry.owned(job["id"], owner):
                    raise LeaseReleased
                batch = chunks[start : start + _EMBED_BATCH]
                found = checkpoints.pop(start, None)
                if found:
                    embeddings.extend(_EMBEDDINGS.validate_json(found))
                    continue
                self._storage.require_space(0, capacity.minimum_free_disk_bytes)
                result = embed(batch)
                if len(result) != len(batch):
                    raise AppException(
                        "Embedding response is incomplete.", status_code=503
                    )
                payload = _EMBEDDINGS.dump_json(result).decode("utf-8")
                self._registry.save_checkpoint(
                    job,
                    owner,
                    start,
                    start + len(result),
                    payload,
                    self._clock(),
                    capacity,
                )
                embeddings.extend(result)
            return embeddings

        return from_checkpoints


@lru_cache(maxsize=8)
def _get_ingestion_jobs(
    settings_id: int, metadata: DocumentMetadataStore, storage: LocalDocumentStorage
) -> IngestionJobs:
    return IngestionJobs(get_settings(), metadata, storage)


def get_ingestion_jobs() -> IngestionJobs:
    settings = get_settings()
    return _get_ingestion_jobs(
        id(settings), get_document_metadata_store(), get_document_storage()
    )
