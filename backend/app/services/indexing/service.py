"""Application-facing document indexing and lifecycle orchestration service."""

from __future__ import annotations

import logging
from collections.abc import Callable
from functools import wraps
from inspect import signature
from threading import RLock
from time import time
from typing import Any
from uuid import uuid4

from fastapi import Depends

from app.core.config import Settings
from app.core.config import settings as default_settings
from app.core.demo import current_workspace_capacity
from app.core.exceptions import AppException, NotFoundError
from app.core.workspace import get_workspace_id
from app.services.analytics.cache import dataset_cache
from app.services.cache.search_cache import SearchCache, get_default_search_cache
from app.services.chunking.chunkers.fixed_size import FixedSizeChunker
from app.services.chunking.models import Chunk
from app.services.chunking.service import ChunkingService
from app.services.documents.job_registry import IngestionRegistry
from app.services.documents.metadata_store import (
    DocumentMetadataStore,
    get_document_metadata_store,
)
from app.services.documents.models import Document
from app.services.documents.service import DocumentIngestionService
from app.services.documents.storage import LocalDocumentStorage, get_document_storage
from app.services.embeddings.models import Embedding
from app.services.embeddings.service import EmbeddingService
from app.services.indexing.models import IndexingResult
from app.services.intelligence.outlines import delete_outline, save_outline
from app.services.vector_store.service import VectorStoreService

logger = logging.getLogger(__name__)
_workspace_locks = tuple(RLock() for _ in range(64))


def _workspace_mutation(operation):
    params = signature(operation)

    @wraps(operation)
    def guarded(*args, **kwargs):
        request = params.bind(*args, **kwargs)
        workspace_id = request.arguments.get("workspace_id", "default")
        with _workspace_locks[hash(workspace_id) % len(_workspace_locks)]:
            return operation(*args, **kwargs)

    return guarded


class DocumentIndexingService:
    """Orchestrates chunking, embedding, vector storage, and persistent lifecycle."""

    def __init__(
        self,
        chunking_service: ChunkingService,
        embedding_service: EmbeddingService,
        vector_store_service: VectorStoreService,
        settings: Settings | None = None,
        search_cache: SearchCache | None = None,
        metadata_store: DocumentMetadataStore | None = None,
        storage: LocalDocumentStorage | None = None,
    ) -> None:
        self._chunking_service = chunking_service
        self._embedding_service = embedding_service
        self._vector_store_service = vector_store_service
        self._settings = settings or default_settings
        self._search_cache = (
            search_cache if search_cache is not None else get_default_search_cache()
        )
        self._metadata_store = metadata_store or get_document_metadata_store()
        self._storage = storage or get_document_storage()
        self._vector_store_service.metadata_store = self._metadata_store

    def purge_expired_demo_vectors(self, cutoff: int, retained: list[str]) -> None:
        self._vector_store_service.purge_expired_demo_vectors(cutoff, retained)

    def document_exists(self, document_id: str, workspace_id: str = "default") -> bool:
        """Return True if vectors for document exist in workspace or metadata store."""
        if not workspace_id or not workspace_id.strip():
            raise AppException(
                "workspace_id is required.",
                code="missing_workspace_id",
                status_code=400,
            )
        # Check authoritative metadata store first
        doc = self._metadata_store.get_document(document_id, workspace_id)
        if doc and doc["status"] in {"active", "deleting"}:
            return True
        # Check vector store
        return self._vector_store_service.document_exists(document_id, workspace_id)

    def list_documents(
        self,
        workspace_id: str = "default",
        limit: int | None = None,
        offset: int = 0,
        search: str = "",
        file_type: str = "",
    ) -> list[dict[str, Any]]:
        """Return distinct documents and metadata belonging to workspace_id."""
        if not workspace_id or not workspace_id.strip():
            raise AppException(
                "workspace_id is required.",
                code="missing_workspace_id",
                status_code=400,
            )

        stored = self._metadata_store.list_documents(
            workspace_id,
            status="active",
            limit=limit,
            offset=offset,
            search=search,
            file_type=file_type,
        )
        if stored:
            return stored

        # Metadata remains authoritative after managed documents are deleted.
        if self._metadata_store.has_documents(workspace_id):
            return []
        legacy = [
            doc
            for doc in self._vector_store_service.list_documents(workspace_id)
            if search.lower() in doc.get("filename", "").lower()
            and (
                not file_type
                or doc.get("filename", "").lower().endswith(f".{file_type.lower()}")
            )
        ]
        return legacy[offset:] if limit is None else legacy[offset : offset + limit]

    def list_document_versions(
        self, document_id: str, workspace_id: str = "default"
    ) -> list[dict[str, Any]]:
        """Return version history for a specific document."""
        return self._metadata_store.list_versions(document_id, workspace_id)

    @_workspace_mutation
    def remove_version(
        self, document_id: str, version_id: str, workspace_id: str
    ) -> bool:
        versions = self._metadata_store.list_versions(document_id, workspace_id)
        target = next(
            (item for item in versions if item["version_id"] == version_id), None
        )
        if not target or target["status"] != "superseded":
            return False
        filename, path = target["filename"], target["file_path"]
        shared = any(
            item["version_id"] != version_id and item["file_path"] == path
            for item in versions
        )
        if path and not shared:
            removed = self._storage.delete_file(
                workspace_id, document_id, filename, file_path=path
            )
            if not removed and self._storage.file_exists(
                workspace_id, document_id, filename, file_path=path
            ):
                raise AppException(
                    "Removal is incomplete. Retry deleting the historical version.",
                    status_code=503,
                )
        return self._metadata_store.remove_version(
            workspace_id, document_id, version_id
        )

    @_workspace_mutation
    def cleanup_stale_indexes(self, workspace_id: str) -> int:
        stages = self._metadata_store.stale_index_stages(workspace_id, time() - 86400)
        removed = 0
        for stage in stages:
            document_id, generation = stage["document_id"], stage["generation"]
            doc = self._metadata_store.get_document(document_id, workspace_id)
            if not doc or doc["index_generation"] != generation:
                ids = self._vector_store_service.document_vector_ids(
                    document_id, workspace_id
                )
                if not self._remove_vectors(
                    [item for item in ids if item.startswith(f"{generation}_")],
                    workspace_id,
                ):
                    continue
                path = stage["file_path"]
                if path and not self._remove_retained_file(
                    workspace_id, document_id, stage["filename"], path
                ):
                    continue
            self._metadata_store.finish_index_stage(workspace_id, generation)
            removed += 1
        return removed

    def _remove_retained_file(self, workspace_id, document_id, filename, path) -> bool:
        return self._storage.delete_file(
            workspace_id,
            document_id,
            filename,
            file_path=path,
        ) or not self._storage.file_exists(
            workspace_id, document_id, filename, file_path=path
        )

    def preview_document(self, document_id: str, workspace_id: str) -> dict[str, Any]:
        meta = self._metadata_store.get_document(document_id, workspace_id)
        if not meta or meta["status"] != "active":
            raise NotFoundError("The document is unavailable in this workspace.")
        try:
            raw = self._storage.read_file(
                workspace_id, document_id, meta["filename"], file_path=meta["file_path"]
            )
        except FileNotFoundError as exc:
            raise NotFoundError(
                "The retained source is unavailable. Re-upload the original document."
            ) from exc
        parsed = DocumentIngestionService().ingest(
            meta["filename"], raw, meta["media_type"]
        )
        return {
            "filename": parsed.filename,
            "text": parsed.text[:24_000],
            "truncated": len(parsed.text) > 24_000,
        }

    @_workspace_mutation
    def delete_document(self, document_id: str, workspace_id: str = "default") -> bool:
        """Delete vectors and persistent files for document strictly in workspace."""
        if not workspace_id or not workspace_id.strip():
            raise AppException(
                "workspace_id is required.",
                code="missing_workspace_id",
                status_code=400,
            )
        if not document_id or not document_id.strip():
            raise AppException(
                "document_id is required.",
                code="missing_document_id",
                status_code=400,
            )

        exists_in_meta = (
            self._metadata_store.get_document(document_id, workspace_id) is not None
        )
        exists_in_vs = self._vector_store_service.document_exists(
            document_id, workspace_id
        )

        if not exists_in_meta and not exists_in_vs:
            return False

        # 1. Transition state to 'deleting' in metadata store to block new queries
        self._metadata_store.begin_deletion(document_id, workspace_id)

        # 2. Evict vectors from vector store
        if exists_in_vs:
            self._vector_store_service.delete_document(
                document_id, workspace_id=workspace_id
            )

        # 3. Prune retained raw files if present
        meta = self._metadata_store.get_document(document_id, workspace_id)
        if meta and meta.get("filename"):
            versions = self._metadata_store.list_versions(document_id, workspace_id)
            for filename, path in {
                (record["filename"], record["file_path"])
                for record in [meta, *versions]
            }:
                removed = self._storage.delete_file(
                    workspace_id, document_id, filename, file_path=path
                )
                if not removed and self._storage.file_exists(
                    workspace_id, document_id, filename, file_path=path
                ):
                    raise AppException(
                        "Removal is incomplete. Retry deleting the document.",
                        status_code=503,
                    )

        jobs = IngestionRegistry(self._metadata_store)
        jobs.discard_cancelled(
            workspace_id,
            lambda row: (
                self._remove_retained_file(
                    workspace_id, document_id, row["filename"], row["source_path"]
                )
                or not self._storage.file_exists(
                    workspace_id,
                    document_id,
                    row["filename"],
                    file_path=row["source_path"],
                )
            ),
            document_id,
        )
        if jobs.has_retained_sources(workspace_id, document_id):
            raise AppException(
                "An ingestion worker is closing this file. Retry deletion shortly.",
                code="document_cleanup_pending",
                status_code=503,
            )
        delete_outline(
            workspace_id, document_id, db_path=self._metadata_store.database_path
        )

        # 4. Finalize state in metadata store
        self._metadata_store.delete_document(
            document_id, workspace_id, clear_sources=True
        )
        dataset_cache.invalidate(workspace_id, document_id)

        # 5. Invalidate search cache
        if self._search_cache is not None:
            self._search_cache.invalidate_workspace(workspace_id)

        return True

    @_workspace_mutation
    def index_document(
        self,
        document: Document,
        workspace_id: str = "default",
        raw_content: bytes | None = None,
    ) -> IndexingResult:
        """Publish an upload after its raw source and vectors exist."""
        if not workspace_id or not workspace_id.strip():
            raise AppException("workspace_id is required.", status_code=400)
        existing = self._metadata_store.get_document(document.id, workspace_id)
        if existing and existing["status"] == "active":
            generation = existing["index_generation"]
            if generation:
                ids = self._vector_store_service.document_vector_ids(
                    document.id, workspace_id
                )
                indexed = (
                    sum(item.startswith(f"{generation}_") for item in ids)
                    == existing["chunks_indexed"]
                )
            else:
                indexed = self._vector_store_service.document_exists(
                    document.id, workspace_id
                )
            if indexed:
                return IndexingResult(document_id=document.id, chunks_indexed=0)

        return self._publish(document, document.id, workspace_id, raw_content, existing)

    @_workspace_mutation
    def index_retained_document(
        self,
        document: Document,
        workspace_id: str,
        *,
        source_path: str,
        source_size: int,
        embed: Callable[
            [list[Chunk], Callable[[list[Chunk]], list[Embedding]]], list[Embedding]
        ],
        on_publish: Callable[[], None],
        publish_lease: tuple[str, str] | None = None,
    ) -> IndexingResult:
        """Publish a retained job with a replayable embedding stage."""
        existing = self._metadata_store.get_document(document.id, workspace_id)
        if existing and existing["status"] == "active":
            on_publish()
            if existing["file_path"] != source_path:
                self._storage.delete_file(
                    workspace_id, document.id, document.filename, file_path=source_path
                )
            return IndexingResult(
                document_id=document.id, chunks_indexed=existing["chunks_indexed"]
            )
        return self._publish(
            document,
            document.id,
            workspace_id,
            None,
            existing,
            retained_source=(source_path, source_size),
            embed=embed,
            on_publish=on_publish,
            publish_lease=publish_lease,
        )

    @_workspace_mutation
    def replace_document(
        self,
        document_id: str,
        new_document: Document,
        raw_content: bytes,
        workspace_id: str = "default",
    ) -> IndexingResult:
        """Publish a replacement after staging its source and vectors."""
        existing = self._metadata_store.get_document(document_id, workspace_id)
        if not existing or existing["status"] != "active":
            raise NotFoundError(
                "The original document is unavailable in this workspace."
            )
        versions = self._metadata_store.list_versions(document_id, workspace_id)
        if sum(item["status"] != "deleted" for item in versions) >= max(
            1, self._settings.max_retained_versions
        ):
            raise AppException(
                "This document has reached its version limit. "
                "Remove a historical version first.",
                status_code=409,
                code="document_version_limit_exceeded",
            )
        return self._publish(
            new_document, document_id, workspace_id, raw_content, existing, replace=True
        )

    @_workspace_mutation
    def reindex_document(
        self, document_id: str, workspace_id: str = "default"
    ) -> IndexingResult:
        """Build a fresh generation from the current retained source."""
        existing = self._metadata_store.get_document(document_id, workspace_id)
        if not existing or existing["status"] != "active":
            raise NotFoundError("The document is unavailable in this workspace.")

        filename = existing["filename"]
        try:
            raw_bytes = self._storage.read_file(
                workspace_id, document_id, filename, file_path=existing["file_path"]
            )
        except FileNotFoundError as exc:
            raise AppException(
                "Re-upload the original file to rebuild this legacy document's index.",
                code="source_file_unavailable",
                status_code=400,
            ) from exc
        ingestion_service = DocumentIngestionService(
            max_upload_bytes=current_workspace_capacity(self._settings).max_upload_bytes
        )
        document = ingestion_service.ingest(filename, raw_bytes, existing["media_type"])
        return self._publish(
            document, document_id, workspace_id, None, existing, reindex=True
        )

    def _publish(
        self,
        document: Document,
        document_id: str,
        workspace_id: str,
        raw_content: bytes | None,
        existing: dict[str, Any] | None,
        *,
        replace: bool = False,
        reindex: bool = False,
        retained_source: tuple[str, int] | None = None,
        embed: Callable[
            [list[Chunk], Callable[[list[Chunk]], list[Embedding]]], list[Embedding]
        ]
        | None = None,
        on_publish: Callable[[], None] | None = None,
        publish_lease: tuple[str, str] | None = None,
    ) -> IndexingResult:
        cap = current_workspace_capacity(self._settings)
        if existing and existing["status"] == "deleting":
            raise AppException(
                "The document is still being removed. Retry after removal completes.",
                code="document_cleanup_pending",
                status_code=409,
            )
        reservations = self._metadata_store.ingestion_reservations(workspace_id)
        new_document = not existing or existing["status"] != "active"
        pending_documents = reservations[0] if retained_source is None else 0
        if (
            new_document
            and self._metadata_store.document_count(workspace_id) + pending_documents
            >= cap.max_documents
        ):
            raise AppException(
                f"This workspace can retain up to {cap.max_documents} documents. "
                "Delete one before uploading.",
                code="workspace_document_limit_exceeded",
                status_code=429,
            )
        if raw_content is not None and (
            self._metadata_store.retained_bytes(workspace_id)
            + reservations[1]
            + len(raw_content)
            > cap.max_workspace_bytes
        ):
            raise AppException(
                "Delete files to free workspace storage before uploading.",
                code="workspace_storage_limit_exceeded",
                status_code=429,
            )
        if raw_content is not None:
            self._storage.require_space(len(raw_content), cap.minimum_free_disk_bytes)
        chunks = self._chunking_service.chunk_document(document)
        if not chunks:
            if raw_content is not None or reindex or retained_source is not None:
                raise AppException(
                    "This document has no indexable text.",
                    code="empty_document",
                    status_code=400,
                )
            return IndexingResult(document_id=document_id, chunks_indexed=0)

        old_ids = (
            self._vector_store_service.document_vector_ids(document_id, workspace_id)
            if existing
            else []
        )
        if (
            self._vector_store_service.count(workspace_id)
            - len(old_ids)
            + len(chunks)
            + (reservations[2] if retained_source is None else 0)
            > cap.max_chunks
        ):
            raise AppException(
                f"This workspace can retain up to {cap.max_chunks} indexed chunks. "
                "Delete files or upload a smaller document.",
                code="workspace_chunk_limit_exceeded",
                status_code=429,
            )

        generation = (
            uuid4().hex
            if raw_content is not None or reindex or retained_source
            else None
        )
        indexed_at = document.ingested_at.isoformat()
        for chunk in chunks:
            chunk.metadata.update(
                workspace_id=workspace_id,
                indexed_at=indexed_at,
                chunk_index=chunk.index,
                media_type=document.media_type,
            )
        default_embed = self._embedding_service.embed_chunks
        embeddings = embed(chunks, default_embed) if embed else default_embed(chunks)
        if len(embeddings) != len(chunks):
            raise AppException(
                "The embedding service returned an incomplete index.", status_code=503
            )
        for emb in embeddings:
            emb.metadata.update(workspace_id=workspace_id, document_id=document_id)
            if generation is not None:
                emb.metadata.update(index_generation=generation, managed_index=True)
                emb.source_id = f"{generation}_{emb.source_id}"

        if on_publish:
            on_publish()
        if generation:
            expected_path = (
                self._storage.relative_version_path(
                    workspace_id,
                    document_id,
                    document.filename,
                    generation,
                )
                if raw_content is not None
                else None
            )
            self._metadata_store.track_index_stage(
                workspace_id,
                document_id,
                generation,
                document.filename,
                expected_path,
            )
        staged_file = None
        vectors_started = False
        try:
            if raw_content is not None:
                staged_file = self._storage.save_file(
                    workspace_id,
                    document_id,
                    document.filename,
                    raw_content,
                    version=generation,
                )
            vectors_started = True
            self._vector_store_service.store_embeddings(
                embeddings, workspace_id=workspace_id
            )
            publish = (
                self._metadata_store.create_replacement_version
                if replace
                else self._metadata_store.record_document
            )
            publish(
                document_id=document_id,
                workspace_id=workspace_id,
                filename=document.filename,
                content_hash=document.id,
                media_type=document.media_type,
                size_bytes=len(raw_content)
                if raw_content is not None
                else (
                    retained_source[1]
                    if retained_source
                    else (existing or {}).get("size_bytes", 0)
                ),
                chunks_indexed=len(chunks),
                file_path=staged_file
                or (
                    retained_source[0]
                    if retained_source
                    else (existing or {}).get("file_path")
                ),
                index_generation=generation,
                expected_state=(existing["status"], existing["updated_at"])
                if existing
                else (),
                publish_lease=publish_lease,
            )
        except Exception:
            source_clean = True
            vectors_clean = True
            if staged_file:
                source_clean = self._remove_retained_file(
                    workspace_id,
                    document_id,
                    document.filename,
                    staged_file,
                )
            if vectors_started:
                vectors_clean = self._remove_vectors(
                    [item.source_id for item in embeddings], workspace_id
                )
            if generation and source_clean and vectors_clean:
                self._metadata_store.finish_index_stage(workspace_id, generation)
            raise

        new_ids = {item.source_id for item in embeddings}
        removed = self._remove_vectors(
            [item for item in old_ids if item not in new_ids], workspace_id
        )
        old_generation = (existing or {}).get("index_generation")
        if not removed and old_generation:
            self._metadata_store.track_index_stage(
                workspace_id,
                document_id,
                old_generation,
                None,
                None,
            )
        if self._search_cache is not None:
            self._search_cache.invalidate_workspace(workspace_id)
        if replace:
            dataset_cache.invalidate(workspace_id, document_id)
        if generation is not None:
            save_outline(
                workspace_id,
                document_id,
                generation,
                chunks,
                db_path=self._metadata_store.database_path,
            )
        return IndexingResult(document_id=document_id, chunks_indexed=len(chunks))

    @_workspace_mutation
    def rebuild_derived_document(self, document_id: str, workspace_id: str) -> int:
        """Rebuild lexical passages and outlines from the active vector payloads."""
        document = self._metadata_store.get_document(document_id, workspace_id)
        if not document or document["status"] != "active":
            raise NotFoundError("The document is unavailable in this workspace.")
        generation = document["index_generation"]
        if not generation:
            raise AppException(
                "Reindex this legacy document from a retained or replacement source.",
                code="legacy_reindex_required",
                status_code=409,
            )
        prefix = f"{generation}_"
        ids = [
            item
            for item in self._vector_store_service.document_vector_ids(
                document_id, workspace_id
            )
            if item.startswith(prefix)
        ]
        chunks = []
        for start in range(0, len(ids), 100):
            for record in self._vector_store_service.retrieve(
                ids[start : start + 100], workspace_id
            ):
                metadata = record.metadata
                text = metadata.get("text")
                index = metadata.get("chunk_index")
                if (
                    metadata.get("workspace_id") == workspace_id
                    and metadata.get("document_id") == document_id
                    and metadata.get("index_generation") == generation
                    and isinstance(index, int)
                    and isinstance(text, str)
                    and text
                ):
                    chunks.append(
                        Chunk(
                            id=record.id.removeprefix(prefix),
                            document_id=document_id,
                            index=index,
                            text=text,
                            character_count=len(text),
                            metadata=metadata,
                        )
                    )
        chunks.sort(key=lambda chunk: chunk.index)
        if not chunks or len(chunks) != document["chunks_indexed"]:
            raise AppException(
                "The active passages are unavailable. Reindex the retained source.",
                code="passage_payloads_incomplete",
                status_code=409,
            )
        if not save_outline(
            workspace_id,
            document_id,
            generation,
            chunks,
            db_path=self._metadata_store.database_path,
        ):
            raise AppException(
                "Derived data could not be written. Retry shortly.", status_code=503
            )
        return len(chunks)

    def _remove_vectors(self, ids: list[str], workspace_id: str) -> bool:
        if ids:
            try:
                self._vector_store_service.delete(ids, workspace_id=workspace_id)
            except Exception:
                logger.warning("Could not remove inactive document vectors.")
                return False
        return True

    def reindex_workspace(self, workspace_id: str = "default") -> dict[str, Any]:
        """Reindex all active documents with retained source files in a workspace."""
        active_docs = self._metadata_store.list_documents(workspace_id, status="active")
        total = len(active_docs)
        reindexed = 0
        skipped_legacy = 0
        failed = 0

        for doc in active_docs:
            doc_id = doc["document_id"]
            try:
                self.reindex_document(doc_id, workspace_id)
                reindexed += 1
            except AppException as exc:
                if exc.code == "source_file_unavailable":
                    skipped_legacy += 1
                else:
                    failed += 1
            except Exception:
                failed += 1

        return {
            "workspace_id": workspace_id,
            "total_documents": total,
            "reindexed": reindexed,
            "skipped_legacy": skipped_legacy,
            "failed": failed,
        }


def get_indexing_service(
    _workspace_id: str = Depends(get_workspace_id),
) -> DocumentIndexingService:
    """FastAPI dependency that constructs the document indexing service."""
    from app.core.config import settings

    chunking_service = ChunkingService(
        chunker=FixedSizeChunker(
            chunk_size=settings.chunk_size,
            chunk_overlap=settings.chunk_overlap,
        )
    )
    embedding_service = EmbeddingService()
    vector_store_service = VectorStoreService()

    return DocumentIndexingService(
        chunking_service=chunking_service,
        embedding_service=embedding_service,
        vector_store_service=vector_store_service,
        search_cache=get_default_search_cache(),
        metadata_store=get_document_metadata_store(),
        storage=get_document_storage(),
    )
