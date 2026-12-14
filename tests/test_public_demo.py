"""Guest admission and quota regressions using the real registry and intake."""

from time import time
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

import app.main as application
from app.core.config import Settings, get_settings
from app.core.demo import DemoSession, active_demo, demo_provider_call
from app.core.exceptions import AppException
from app.core.workspace_registry import WorkspaceRegistry, get_workspace_registry
from app.services.documents import jobs as ingestion
from app.services.documents.metadata_store import DocumentMetadataStore
from app.services.documents.storage import LocalDocumentStorage
from app.services.llm.manager import LLMManager
from app.services.llm.service import LLMService
from app.services.rag.models import RAGRequest
from app.services.rag.service import RAGService
from app.services.retrieval.models import RetrievedChunk
from app.services.vector_store.models import StoredVector
from app.services.vector_store.providers.chroma import ChromaVectorStoreProvider
from app.services.vector_store.providers.qdrant import QdrantVectorStoreProvider

ORIGIN = "https://demo.example.test"
LAUNCH = "/api/v1/workspaces/demo"
CAPACITY = "/api/v1/storage/capacity"


@pytest.fixture
def demo(tmp_path, monkeypatch):
    settings = Settings(
        _env_file=None,
        public_demo_enabled=True,
        public_demo_origin=ORIGIN,
        workspace_auth_enforce=True,
        deployment_profile="cloud",
        demo_launches_per_ip_hour=1,
        demo_requests_per_session_minute=1,
        demo_generation_calls_per_day=1,
    )
    db = str(tmp_path / "demo.db")
    registry = WorkspaceRegistry(db)
    jobs = ingestion.IngestionJobs(
        settings, DocumentMetadataStore(db), LocalDocumentStorage(tmp_path / "sources")
    )
    monkeypatch.setattr(application, "settings", settings)
    monkeypatch.setattr(application, "get_workspace_registry", lambda: registry)
    monkeypatch.setattr(ingestion, "get_workspace_registry", lambda: registry)
    overrides = application.app.dependency_overrides
    monkeypatch.setitem(overrides, get_settings, lambda: settings)
    monkeypatch.setitem(overrides, get_workspace_registry, lambda: registry)
    monkeypatch.setitem(overrides, ingestion.get_ingestion_jobs, lambda: jobs)
    return settings, registry, jobs


def test_guest_launch_isolation_rate_limits_and_expiry(demo):
    _, registry, jobs = demo
    visitor = TestClient(application.app, base_url=ORIGIN, client=("192.0.2.5", 1000))
    other = TestClient(application.app, base_url=ORIGIN, client=("192.0.2.5", 1001))
    fresh = TestClient(application.app, base_url=ORIGIN, client=("192.0.2.6", 1002))
    assert visitor.post(LAUNCH).status_code == 403
    assert visitor.post("/api/v1/workspaces", json={"name": "Admin"}).status_code == 403
    origin = {"Origin": ORIGIN}
    launch = visitor.post(LAUNCH, headers=origin)
    assert launch.status_code == 200
    cookie = launch.headers["set-cookie"].lower()
    assert all(flag in cookie for flag in ("secure", "httponly", "samesite=strict"))
    metadata = launch.json()
    assert "token" not in metadata
    workspace = metadata["workspace_id"]
    headers = {"X-KIP-Workspace-ID": workspace}
    assert visitor.post(LAUNCH, headers=origin).json()["workspace_id"] == workspace
    assert other.get(CAPACITY, headers=headers).status_code == 401
    assert other.post(LAUNCH, headers=origin).status_code == 429
    limit = visitor.get(CAPACITY, headers=headers)
    assert limit.json()["limits"]["upload_bytes"] == 10 * 1024 * 1024
    assert visitor.get(CAPACITY, headers=headers).status_code == 429

    now = int(time())
    with registry.conversation_connection() as db:
        db.execute(
            "UPDATE demo_workspaces SET expires_at=? WHERE workspace_id=?",
            (now - 181, workspace),
        )
    expired = visitor.get(CAPACITY, headers=headers)
    assert expired.status_code == 401
    assert expired.json()["error"]["code"] == "demo_expired"
    assert visitor.get("/api/v1/workspaces/session").json() == []
    assert fresh.post(LAUNCH, headers=origin).json()["workspace_id"] != workspace
    regular, _ = registry.create_workspace("Regular workspace")
    jobs._indexer = Mock()
    jobs._cleanup_demos()
    assert registry.get_workspace(workspace) is None
    assert registry.get_workspace(regular["workspace_id"]) is not None


def test_public_workspace_samples_and_recovery_are_optional(demo):
    settings, registry, jobs = demo
    settings.demo_requests_per_session_minute = 10
    origin = {"Origin": ORIGIN}
    visitor = TestClient(application.app, base_url=ORIGIN, client=("192.0.2.8", 1000))
    other = TestClient(application.app, base_url=ORIGIN, client=("192.0.2.9", 1001))
    workspace = visitor.post(LAUNCH, headers=origin).json()["workspace_id"]
    headers = {"X-KIP-Workspace-ID": workspace}
    assert jobs.list_batches(workspace, 10, 0) == []
    old_deadline = int(time()) + 60
    with registry.conversation_connection() as db:
        db.execute(
            "UPDATE demo_workspaces SET expires_at=? WHERE workspace_id=?",
            (old_deadline, workspace),
        )
    response = visitor.post("/api/v1/workspaces/recovery", headers=headers)
    assert response.status_code == 200
    assert registry.demo_expiry(workspace) > old_deadline
    bearer = {**headers, "Authorization": f"Bearer {response.json()['token']}"}
    assert other.post("/api/v1/workspaces/session", headers=bearer).status_code == 200
    assert other.get(CAPACITY, headers=headers).status_code == 200
    launched = other.post(LAUNCH + "?include_samples=true", headers=origin)
    assert launched.json()["workspace_id"] == workspace
    assert jobs.list_batches(workspace, 10, 0) == []
    other.cookies.clear()
    new_id = other.post(LAUNCH + "?include_samples=true", headers=origin).json()[
        "workspace_id"
    ]
    (batch,) = jobs.list_batches(new_id, 10, 0)
    assert batch["total_files"] == 3


def test_shared_guest_budget_reports_daily_quota(demo):
    settings, registry, _ = demo
    for index in range(2):
        session = DemoSession(f"guest_{index}", int(time()) + 60, registry, settings)
        token = active_demo.set(session)
        try:
            if index == 0:
                with demo_provider_call("generation"):
                    pass
            else:
                retrieval = Mock()
                retrieval.search.return_value = [
                    RetrievedChunk(id="example", text="The sample route runs daily.")
                ]
                provider = Mock()
                rag = RAGService(retrieval, LLMService(LLMManager(provider=provider)))
                with pytest.raises(
                    AppException, match="AI quota is exhausted"
                ) as error:
                    rag.answer(
                        RAGRequest(
                            query="When does the route run?",
                            workspace_id=session.workspace_id,
                        )
                    )
                assert error.value.status_code == 429
                provider.generate.assert_not_called()
        finally:
            active_demo.reset(token)


@pytest.mark.parametrize("backend", ["chroma", "qdrant"])
def test_expired_vector_cleanup_keeps_regular_and_active_points(backend):
    provider = (
        ChromaVectorStoreProvider("public_workspace_cleanup", embedding_dimensions=2)
        if backend == "chroma"
        else QdrantVectorStoreProvider(url=":memory:", embedding_dimensions=2)
    )
    for workspace, expiry in (("regular", None), ("expired", 5), ("active", 5)):
        metadata = {"kip_demo_expires_at": expiry} if expiry else {}
        provider.upsert(
            [StoredVector(id="chunk", vector=[1.0, 0.0], metadata=metadata)], workspace
        )
    provider.purge_expired_demo_vectors(10, ["active"])
    assert provider.count("expired") == 0
    assert provider.count("active") == provider.count("regular") == 1
