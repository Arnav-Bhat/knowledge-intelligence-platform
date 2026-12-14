"""Application-facing vector store service."""

from collections.abc import Sequence
from hashlib import sha256
from typing import Any

from app.core.demo import active_demo
from app.services.cache.search_cache import SearchCache, get_default_search_cache
from app.services.documents.metadata_store import get_document_metadata_store
from app.services.embeddings.models import Embedding
from app.services.vector_store.manager import VectorStoreManager
from app.services.vector_store.models import StoredVector, VectorSearchResult

_VECTOR_BATCH_SIZE = 256
DEMO_VECTOR_EXPIRY = "kip_demo_expires_at"


class VectorStoreService:
    """Provides high-level vector storage operations scoped to workspaces."""

    def __init__(
        self,
        manager: VectorStoreManager | None = None,
        search_cache: SearchCache | None = None,
    ) -> None:
        self._manager = manager or VectorStoreManager()
        self.metadata_store = get_document_metadata_store() if manager is None else None
        self._search_cache = (
            search_cache if search_cache is not None else get_default_search_cache()
        )

    def store_embeddings(
        self, embeddings: Sequence[Embedding], workspace_id: str = "default"
    ) -> None:
        """Convert Embeddings to StoredVectors and upsert them for workspace."""
        if not embeddings:
            return

        records = []
        demo = active_demo.get()
        for emb in embeddings:
            metadata = emb.metadata.copy()
            metadata.pop(DEMO_VECTOR_EXPIRY, None)
            if demo is not None and demo.workspace_id == workspace_id:
                metadata[DEMO_VECTOR_EXPIRY] = demo.expires_at
            records.append(
                StoredVector(
                    id=emb.source_id,  # Preserve source chunk ID as record ID
                    vector=emb.vector,
                    metadata=metadata,
                )
            )

        for start in range(0, len(records), _VECTOR_BATCH_SIZE):
            self._manager.provider.upsert(
                records[start : start + _VECTOR_BATCH_SIZE], workspace_id=workspace_id
            )

    def purge_expired_demo_vectors(
        self, cutoff: int, retained: Sequence[str] = ()
    ) -> None:
        self._manager.provider.purge_expired_demo_vectors(cutoff, retained)

    def retrieve(
        self, ids: Sequence[str], workspace_id: str = "default"
    ) -> list[StoredVector]:
        """Retrieve stored vectors by their identifiers within a workspace."""
        return self._manager.provider.retrieve(ids, workspace_id=workspace_id)

    def delete(self, ids: Sequence[str], workspace_id: str = "default") -> None:
        """Delete stored vectors by their identifiers within a workspace."""
        for start in range(0, len(ids), _VECTOR_BATCH_SIZE):
            self._manager.provider.delete(
                ids[start : start + _VECTOR_BATCH_SIZE], workspace_id=workspace_id
            )

    def count(self, workspace_id: str | None = None) -> int:
        """Return vector count in collection, optionally scoped to workspace."""
        return self._manager.provider.count(workspace_id=workspace_id)

    def document_exists(self, document_id: str, workspace_id: str = "default") -> bool:
        """Check if any vectors exist for the given document_id in the workspace."""
        return self._manager.provider.document_exists(
            document_id=document_id, workspace_id=workspace_id
        )

    def delete_document(self, document_id: str, workspace_id: str = "default") -> None:
        """Delete all vectors belonging to document_id within workspace_id."""
        self._manager.provider.delete_document(
            document_id=document_id, workspace_id=workspace_id
        )
        if self._search_cache is not None:
            self._search_cache.invalidate_workspace(workspace_id)

    def list_documents(self, workspace_id: str = "default") -> list[dict[str, Any]]:
        """List documents and metadata belonging to workspace_id."""
        return self._manager.provider.list_documents(workspace_id=workspace_id)

    def document_vector_ids(self, document_id: str, workspace_id: str) -> list[str]:
        return self._manager.provider.document_vector_ids(document_id, workspace_id)

    def index_cache_key(self, workspace_id: str) -> str:
        if self.metadata_store is None:
            return ""
        active, legacy_exclusions = self.metadata_store.index_visibility(workspace_id)
        return sha256(
            repr((sorted(active), sorted(legacy_exclusions))).encode()
        ).hexdigest()

    def search(
        self,
        query_vector: list[float],
        top_k: int,
        workspace_id: str = "default",
        threshold: float | None = None,
        document_id: str | None = None,
        filters: dict[str, Any] | None = None,
    ) -> list[VectorSearchResult]:
        """Perform a similarity search scoped to workspace_id."""
        visibility = {}
        if self.metadata_store is not None:
            visibility["visibility"] = self.metadata_store.index_visibility(
                workspace_id
            )
        return self._manager.provider.search(
            query_vector=query_vector,
            top_k=top_k,
            workspace_id=workspace_id,
            threshold=threshold,
            document_id=document_id,
            filters=filters,
            **visibility,
        )
