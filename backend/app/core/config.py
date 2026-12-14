"""Application configuration loaded from environment variables and .env files."""

from dataclasses import dataclass, replace
from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Central application settings for the Knowledge Intelligence Platform."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Knowledge Intelligence Platform"
    app_version: str = "2.0.0"
    environment: str = "development"
    debug: bool = False
    log_level: str = "INFO"
    llm_provider: str = "openai"
    llm_model: str = "gpt-4o-mini"
    llm_api_key: str = ""
    max_upload_bytes: int = 10_485_760  # 10 MiB cloud default
    deployment_profile: Literal[
        "cloud", "local", "local_extended", "extended_local"
    ] = "cloud"
    chunk_size: int = 1000
    chunk_overlap: int = 200
    embedding_provider: str = "openai"
    embedding_model: str = "text-embedding-3-small"
    embedding_dimensions: int = 768
    embedding_api_key: str = ""
    embedding_cache_revision: str = "1"
    embedding_quota_project: str = Field(default="", max_length=128)
    embedding_persistent_cache_entries: int = Field(default=8192, ge=0, le=100000)
    embedding_persistent_cache_bytes: int = Field(default=64 * 1024 * 1024, ge=0)
    embedding_requests_per_minute: int = Field(default=0, ge=0)
    embedding_tokens_per_minute: int = Field(default=0, ge=0)
    embedding_requests_per_day: int = Field(default=0, ge=0)
    embedding_concurrency: int = Field(default=4, ge=2)
    embedding_batch_max_inputs: int = Field(default=64, ge=1, le=128)
    embedding_batch_max_tokens: int = Field(default=30000, ge=1)
    embedding_max_input_tokens: int = Field(default=8192, ge=1)
    embedding_local_model_directory: str = ""
    embedding_local_cpu_threads: int = Field(default=2, ge=1, le=16)
    vector_store_provider: str = "chroma"
    vector_store_collection: str = "knowledge_base"
    vector_store_persist_directory: str = "./.chroma_data"
    qdrant_url: str | None = None
    qdrant_api_key: str | None = None
    qdrant_collection: str = "knowledge_base"
    qdrant_timeout_seconds: float = 10.0
    max_documents_per_workspace: int = 50
    max_chunks_per_workspace: int = 5000
    max_workspace_bytes: int = 50 * 1024 * 1024
    retrieval_default_top_k: int = 5
    retrieval_default_threshold: float | None = None
    # Cache configuration
    embedding_cache_capacity: int = 256
    search_cache_capacity: int = 256
    search_cache_ttl_seconds: float = 60.0
    # Timeout configuration (seconds)
    embedding_timeout_seconds: float = 15.0
    llm_timeout_seconds: float = 30.0
    # Thread-pool executor for offloading blocking I/O from the event loop
    retrieval_executor_workers: int = 4
    rag_prompt_version: str = "v1"
    rag_empty_context_message: str = (
        "I could not find relevant information in the knowledge "
        "base to answer your question."
    )
    feedback_webhook_url: str | None = None
    feedback_webhook_token: str | None = None
    feedback_transport_method: str = "POST"
    admin_api_key: str | None = None
    enable_direct_llm_endpoint: bool = False
    workspace_auth_enforce: bool = True
    allow_local_provisioning: bool = False
    public_demo_enabled: bool = False
    public_demo_origin: str = ""
    public_demo_render_edge: bool = False
    demo_ttl_minutes: int = Field(default=30, ge=1, le=120)
    demo_max_workspaces: int = Field(default=8, ge=1, le=24)
    demo_launches_per_ip_hour: int = Field(default=3, ge=1, le=30)
    demo_launches_per_hour: int = Field(default=12, ge=1, le=60)
    demo_requests_per_session_minute: int = Field(default=120, ge=1, le=300)
    demo_requests_per_ip_minute: int = Field(default=240, ge=1, le=600)
    demo_max_upload_bytes: int = Field(default=262144, ge=4096, le=1048576)
    demo_max_workspace_bytes: int = Field(default=1048576, ge=16384, le=4194304)
    demo_max_documents: int = Field(default=6, ge=3, le=12)
    demo_max_chunks: int = Field(default=256, ge=16, le=1024)
    demo_generation_calls_per_day: int = Field(default=80, ge=1, le=1000)
    demo_embedding_calls_per_day: int = Field(default=160, ge=1, le=1500)
    demo_embedding_tokens_per_day: int = Field(default=150000, ge=1024, le=1000000)
    demo_generation_concurrency: int = Field(default=1, ge=1, le=2)
    dev_startup_id: str = ""
    workspace_db_path: str = "./.data/kip_workspaces.db"
    # Stage B Document Persistence Settings
    document_storage_dir: str = "./.data/document_store"
    minimum_free_disk_bytes: int | None = None
    max_retained_versions: int = 5
    # Stage E Advanced Retrieval Settings
    enable_hybrid_retrieval: bool = False
    enable_reranking: bool = False
    reranker_model: str = "cross-encoder/ms-marco-MiniLM-L-6-v2"

    @model_validator(mode="after")
    def validate_chunking(self) -> Self:
        if self.chunk_size <= 0:
            raise ValueError("chunk_size must be strictly greater than 0")
        if self.chunk_overlap < 0:
            raise ValueError("chunk_overlap must be non-negative")
        if self.chunk_overlap >= self.chunk_size:
            raise ValueError("chunk_overlap must be strictly less than chunk_size")
        return self

    @model_validator(mode="after")
    def validate_public_demo(self) -> Self:
        if not self.public_demo_enabled:
            return self
        origin = urlsplit(self.public_demo_origin)
        loopback = origin.hostname in {"localhost", "127.0.0.1", "::1"}
        if (
            not self.workspace_auth_enforce
            or not origin.hostname
            or any((origin.path, origin.query, origin.fragment, origin.username))
            or (
                origin.scheme != "https"
                and not (
                    origin.scheme == "http"
                    and loopback
                    and self.deployment_profile != "cloud"
                )
            )
        ):
            raise ValueError(
                "The public demo requires workspace auth and a valid origin."
            )
        if self.public_demo_render_edge and not origin.hostname.endswith(
            ".onrender.com"
        ):
            raise ValueError("Render demo IP handling requires an onrender.com origin.")
        return self


settings = Settings()


@dataclass(frozen=True)
class CapacityProfile:
    """Validated resource ceilings for cloud vs local deployment profiles."""

    name: str
    max_upload_bytes: int
    max_workspace_bytes: int
    max_documents: int
    max_chunks: int
    max_top_k: int
    max_evidence_items: int
    max_input_tokens: int
    max_output_tokens: int
    max_agent_rounds: int
    max_agent_retrievals: int
    max_agent_deadline_seconds: float
    max_extracted_bytes: int = 16 * 1024 * 1024
    max_temporary_bytes: int = 64 * 1024 * 1024
    max_checkpoint_bytes: int = 64 * 1024 * 1024
    max_pending_jobs: int = 50
    max_batch_files: int = 20
    minimum_free_disk_bytes: int = 128 * 1024 * 1024


CLOUD_PROFILE = CapacityProfile(
    name="cloud",
    max_upload_bytes=10 * 1024 * 1024,
    max_workspace_bytes=50 * 1024 * 1024,
    max_documents=50,
    max_chunks=5000,
    max_top_k=10,
    max_evidence_items=30,
    max_input_tokens=16384,
    max_output_tokens=4096,
    max_agent_rounds=6,
    max_agent_retrievals=8,
    max_agent_deadline_seconds=90.0,
)

LOCAL_PROFILE = CapacityProfile(
    name="local",
    max_upload_bytes=100 * 1024 * 1024,
    max_workspace_bytes=1024 * 1024 * 1024,
    max_documents=200,
    max_chunks=20000,
    max_top_k=20,
    max_evidence_items=100,
    max_input_tokens=65536,
    max_output_tokens=8192,
    max_agent_rounds=10,
    max_agent_retrievals=8,
    max_agent_deadline_seconds=180.0,
    max_temporary_bytes=256 * 1024 * 1024,
    max_checkpoint_bytes=256 * 1024 * 1024,
    max_pending_jobs=200,
    max_batch_files=100,
    minimum_free_disk_bytes=512 * 1024 * 1024,
)

EXTENDED_LOCAL_PROFILE = replace(
    LOCAL_PROFILE,
    name="local_extended",
    max_upload_bytes=250 * 1024 * 1024,
    max_workspace_bytes=10 * 1024 * 1024 * 1024,
    max_documents=2000,
    max_chunks=200000,
    max_temporary_bytes=512 * 1024 * 1024,
    max_checkpoint_bytes=512 * 1024 * 1024,
    max_pending_jobs=2000,
    minimum_free_disk_bytes=1024 * 1024 * 1024,
)


def get_capacity_profile(settings_obj: Settings | None = None) -> CapacityProfile:
    """Return the active CapacityProfile for the configured deployment_profile."""
    active = settings_obj or settings
    profile = {
        "cloud": CLOUD_PROFILE,
        "local": LOCAL_PROFILE,
        "local_extended": EXTENDED_LOCAL_PROFILE,
        "extended_local": EXTENDED_LOCAL_PROFILE,
    }[active.deployment_profile]
    limits = {
        "max_upload_bytes": "max_upload_bytes",
        "max_workspace_bytes": "max_workspace_bytes",
        "max_documents": "max_documents_per_workspace",
        "max_chunks": "max_chunks_per_workspace",
    }
    return replace(
        profile,
        minimum_free_disk_bytes=(
            profile.minimum_free_disk_bytes
            if active.minimum_free_disk_bytes is None
            else max(0, active.minimum_free_disk_bytes)
        ),
        **{
            key: min(getattr(profile, key), max(1, getattr(active, setting)))
            for key, setting in limits.items()
            if setting in active.model_fields_set
        },
    )


def get_settings() -> Settings:
    return settings
