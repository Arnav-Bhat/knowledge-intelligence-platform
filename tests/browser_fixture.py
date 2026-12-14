"""Loopback-only browser fixture using the real API, parsers and Chroma.

The model substitutes deterministic responses for integration testing only.
"""

import re
import sys
import threading
from contextlib import asynccontextmanager
from unittest.mock import patch

from tests.conftest import DeterministicEmbeddingProvider
from uvicorn import Config, Server

from app.core.config import get_settings, settings
from app.main import app
from app.services.agents.orchestrator import AgentOrchestrator, get_agent_orchestrator
from app.services.chunking.chunkers.fixed_size import FixedSizeChunker
from app.services.chunking.service import ChunkingService
from app.services.documents.jobs import IngestionJobs, get_ingestion_jobs
from app.services.documents.metadata_store import get_document_metadata_store
from app.services.documents.storage import get_document_storage
from app.services.embeddings.manager import EmbeddingManager
from app.services.embeddings.service import EmbeddingService
from app.services.indexing.service import DocumentIndexingService, get_indexing_service
from app.services.llm.base import LLMProvider
from app.services.llm.manager import LLMManager
from app.services.llm.models import LLMRequest, LLMResponse
from app.services.llm.service import LLMService
from app.services.rag.service import RAGService, get_rag_service
from app.services.retrieval.service import RetrievalService
from app.services.vector_store.manager import VectorStoreManager
from app.services.vector_store.providers.chroma import ChromaVectorStoreProvider
from app.services.vector_store.service import VectorStoreService


class FixtureModel(LLMProvider):
    @property
    def name(self) -> str:
        return "browser-fixture"

    def generate(self, request: LLMRequest) -> LLMResponse:
        prompt = request.messages[-1].content
        passages = re.findall(
            r"^\[(E\d+)\] \(doc=([^,]+),[^\n]*\n([^\n]+)", prompt, re.M
        )
        if passages:
            content = "\n\n".join(
                f"## {filename}\n{excerpt} [{citation}]"
                for citation, filename, excerpt in passages
            )
        elif "--- START Source 1" in prompt:
            content = (
                re.search(r"--- START Source 1[^\n]*\n([^\n]+)", prompt)[1]
                + " [Source 1]"
            )
        else:
            content = '{"tool":"finish"}'
        return LLMResponse(
            content=content, model="integration-fixture", provider=self.name
        )


def configure_browser_fixture(path: str) -> None:
    """Use isolated persistent fixture files supplied by the browser runner."""
    metadata = get_document_metadata_store()
    storage = get_document_storage()
    emb = EmbeddingService(
        manager=EmbeddingManager(provider=DeterministicEmbeddingProvider())
    )
    vectors = VectorStoreService(
        manager=VectorStoreManager(
            provider=ChromaVectorStoreProvider(
                collection_name="browser_fixture",
                persist_directory=path,
                embedding_dimensions=8,
            )
        )
    )
    indexing = DocumentIndexingService(
        ChunkingService(FixedSizeChunker(chunk_size=1000, chunk_overlap=200)),
        emb,
        vectors,
        metadata_store=metadata,
        storage=storage,
    )
    retrieval = RetrievalService(embedding_service=emb, vector_store_service=vectors)
    llm = LLMService(manager=LLMManager(provider=FixtureModel()))
    rag = RAGService(
        retrieval_service=retrieval, llm_service=llm, metadata_store=metadata
    )
    agent = AgentOrchestrator(
        retrieval_service=retrieval,
        llm_service=llm,
        metadata_store=metadata,
        document_storage=storage,
    )
    app.dependency_overrides[get_indexing_service] = lambda: indexing
    app.dependency_overrides[get_rag_service] = lambda: rag
    app.dependency_overrides[get_agent_orchestrator] = lambda: agent
    jobs = IngestionJobs(settings, metadata, storage, indexer_factory=lambda: indexing)
    app.dependency_overrides[get_ingestion_jobs] = lambda: jobs
    original_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def fixture_lifespan(application):
        with patch("app.main.get_ingestion_jobs", return_value=jobs):
            async with original_lifespan(application):
                yield

    app.router.lifespan_context = fixture_lifespan


def create_app():
    import os

    # tests.conftest configures in-memory storage for pytest, so the browser
    # runner supplies its isolated Chroma path through a separate variable.
    configure_browser_fixture(os.environ["KIP_BROWSER_CHROMA"])
    if not settings.workspace_auth_enforce or not settings.allow_local_provisioning:
        raise RuntimeError(
            "The browser fixture requires local authenticated workspaces."
        )
    return app


if __name__ == "__main__":
    fixture = create_app()
    fixture.dependency_overrides[get_settings] = lambda: settings.model_copy(
        update={
            "llm_provider": "fixture",
            "llm_model": "deterministic-fixture",
            "embedding_provider": "fixture",
            "embedding_model": "deterministic-fixture-8d",
            "embedding_dimensions": 8,
        }
    )
    server = Server(
        Config(
            fixture,
            host="127.0.0.1",
            port=8765,
            proxy_headers=False,
            access_log=False,
            timeout_graceful_shutdown=3,
        )
    )

    def stop_when_requested():
        sys.stdin.readline()
        server.should_exit = True

    threading.Thread(target=stop_when_requested, daemon=True).start()
    server.run()
