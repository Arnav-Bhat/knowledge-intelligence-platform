"""Embedding manager that selects and hides the configured provider.

Performance instrumentation
----------------------------
``embed()`` records ``embed_ms`` (wall-clock duration via ``time.perf_counter``)
and logs embedding-cache hit/miss at DEBUG level.  No sensitive data (query
text, vectors) is logged.
"""

import logging
import time
from collections.abc import Iterator
from functools import lru_cache

from app.core.config import Settings
from app.core.config import settings as default_settings
from app.core.demo import active_demo, demo_provider_call
from app.core.exceptions import AppException, EmbeddingProviderError
from app.services.cache.embedding_cache import EmbeddingCache
from app.services.embeddings.base import EmbeddingProvider
from app.services.embeddings.checkpoints import EmbeddingCheckpoints
from app.services.embeddings.models import Embedding, EmbeddingInput, EmbeddingRequest
from app.services.embeddings.quota import EmbeddingQuota, estimate_input_tokens

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _runtime():
    return (
        EmbeddingManager._create_provider(default_settings),
        EmbeddingCache(capacity=default_settings.embedding_cache_capacity),
        EmbeddingQuota(default_settings),
    )


class EmbeddingManager:
    """Gateway that exposes a provider-agnostic embed() interface.

    Production requests reuse the provider connection and a scoped query cache.
    Successful indexing batches are checkpointed for retries.
    """

    def __init__(
        self,
        settings: Settings | None = None,
        provider: EmbeddingProvider | None = None,
        embedding_cache: EmbeddingCache | None = None,
    ) -> None:
        self._settings = settings or default_settings
        self._expected_dimensions = (
            None if provider is not None else self._settings.embedding_dimensions
        )
        if settings is None and provider is None and embedding_cache is None:
            self._provider, self._cache, self._quota = _runtime()
        else:
            self._provider = provider or self._create_provider(self._settings)
            self._cache = embedding_cache or EmbeddingCache(
                capacity=self._settings.embedding_cache_capacity
            )
            self._quota = EmbeddingQuota(self._settings, provider=self._provider.name)
        self._checkpoints = EmbeddingCheckpoints(
            self._settings.workspace_db_path,
            self._settings.embedding_persistent_cache_entries,
            self._settings.embedding_persistent_cache_bytes,
        )

    @property
    def provider_name(self) -> str:
        return self._provider.name

    @property
    def embedding_cache(self) -> EmbeddingCache:
        """Expose cache for stats, testing, and external invalidation."""
        return self._cache

    def embed(self, request: EmbeddingRequest) -> list[Embedding]:
        """Invoke the configured provider and return normalized embeddings.

        Requests without a workspace use the legacy calling contract.
        """
        t0 = time.perf_counter()

        if request.workspace_id and (
            request.purpose == "document" or len(request.inputs) > 1
        ):
            return self._embed_checkpointed(request)

        if len(request.inputs) == 1:
            result = self._embed_single_cached(request, t0)
        else:
            result = self._embed_batch(request, t0)

        return result

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _embed_single_cached(
        self, request: EmbeddingRequest, t0: float
    ) -> list[Embedding]:
        """Embed a single input with cache look-up."""
        inp = request.inputs[0]
        model = request.model or self._settings.embedding_model
        output_dim = self._settings.embedding_dimensions or None
        key = inp.text
        if request.workspace_id:
            key = EmbeddingCheckpoints.key(
                request.workspace_id, self._identity(request), inp.text
            ).hex()

        cached_vector = self._cache.get(key, model, output_dim)
        if cached_vector is not None:
            elapsed_ms = (time.perf_counter() - t0) * 1000
            logger.info(
                "embedding_cache=hit embed_ms=%.1f model=%s",
                elapsed_ms,
                model,
            )
            # Reconstruct a full Embedding object from the cached vector
            return [
                Embedding(
                    source_id=inp.source_id,
                    vector=cached_vector,
                    dimensions=len(cached_vector),
                    metadata=inp.metadata.copy(),
                    provider=self._provider.name,
                    model=model,
                )
            ]

        # Cache miss — call the provider
        estimated = self._input_cost(inp)
        embeddings = self._provider_batch(request, estimated)
        elapsed_ms = (time.perf_counter() - t0) * 1000
        logger.info(
            "embedding_cache=miss embed_ms=%.1f model=%s",
            elapsed_ms,
            model,
        )

        # Store result in cache if valid
        if embeddings and embeddings[0].vector:
            self._cache.put(key, model, output_dim, embeddings[0].vector)

        return embeddings

    def _identity(self, request: EmbeddingRequest) -> str:
        return ":".join(
            (
                self._provider.name,
                request.model or self._settings.embedding_model,
                str(self._settings.embedding_dimensions),
                self._settings.embedding_cache_revision,
                request.purpose,
            )
        )

    def _embed_checkpointed(self, request: EmbeddingRequest) -> list[Embedding]:
        identity = self._identity(request)
        keys = [
            self._checkpoints.key(request.workspace_id, identity, item.text)
            for item in request.inputs
        ]
        unique = dict(zip(keys, request.inputs, strict=True))
        model = request.model or self._settings.embedding_model
        dimension = self._settings.embedding_dimensions or None
        document = request.purpose == "document"
        persist = document and active_demo.get() is None
        if document:
            vectors = self._checkpoints.get(list(unique)) if persist else {}
        else:
            vectors = {
                key: value
                for key in unique
                if (value := self._cache.get(key.hex(), model, dimension)) is not None
            }
        possible_dimension = self._expected_dimensions
        vectors = {
            key: vector
            for key, vector in vectors.items()
            if not possible_dimension or len(vector) == possible_dimension
        }
        missing = {item.text: key for key, item in unique.items() if key not in vectors}
        cached = len(vectors)
        calls = estimated_sent = 0
        for batch, tokens in self._batches(
            (item for key, item in unique.items() if key not in vectors),
            document,
        ):
            payload = request.model_copy(update={"inputs": batch})
            result = self._provider_batch(payload, tokens)
            if len(result) != len(batch) or any(
                possible_dimension and len(item.vector) != possible_dimension
                for item in result
            ):
                raise EmbeddingProviderError(
                    "The embedding response did not match the requested batch."
                )
            checkpoint = {
                missing[inp.text]: item.vector
                for inp, item in zip(batch, result, strict=True)
            }
            vectors.update(checkpoint)
            if persist:
                self._checkpoints.put(checkpoint)
            elif not document:
                for key, vector in checkpoint.items():
                    self._cache.put(key.hex(), model, dimension, vector)
            calls += 1
            estimated_sent += tokens

        avoided = (
            sum(estimate_input_tokens(item.text) for item in request.inputs)
            - estimated_sent
        )
        logger.info(
            "embedding_reuse purpose=%s inputs=%d duplicate_inputs=%d cached_inputs=%d "
            "provider_batches=%d estimated_tokens_sent=%d estimated_tokens_avoided=%d",
            request.purpose,
            len(keys),
            len(keys) - len(unique),
            cached,
            calls,
            estimated_sent,
            avoided,
        )
        return [
            Embedding(
                source_id=item.source_id,
                vector=vectors[key],
                dimensions=len(vectors[key]),
                metadata=item.metadata.copy(),
                model=request.model or self._settings.embedding_model,
                provider=self._provider.name,
            )
            for key, item in zip(keys, request.inputs, strict=True)
        ]

    def _embed_batch(self, request: EmbeddingRequest, t0: float) -> list[Embedding]:
        """Embed a batch of inputs, bypassing the cache."""
        embeddings = []
        for inputs, tokens in self._batches(
            iter(request.inputs), request.purpose == "document"
        ):
            batch = request.model_copy(update={"inputs": inputs})
            embeddings.extend(self._provider_batch(batch, tokens))
        elapsed_ms = (time.perf_counter() - t0) * 1000
        logger.debug(
            "embedding_cache=bypass_batch embed_ms=%.1f inputs=%d",
            elapsed_ms,
            len(request.inputs),
        )
        return embeddings

    def _input_cost(self, item: EmbeddingInput) -> int:
        cost = estimate_input_tokens(item.text)
        if cost > min(
            self._settings.embedding_max_input_tokens,
            self._settings.embedding_batch_max_tokens,
        ):
            raise EmbeddingProviderError(
                "One input exceeds the configured embedding passage size.",
                code="provider_context_limit",
            )
        return cost

    def _batches(self, inputs: Iterator[EmbeddingInput], document: bool):
        input_limit = min(
            self._settings.embedding_batch_max_inputs,
            64 if self._provider.name == "gemini" else 128,
        )
        token_limit = self._settings.embedding_batch_max_tokens
        if budget := self._quota.token_budget(document):
            token_limit = min(token_limit, budget)
        batch, tokens = [], 0
        for item in inputs:
            cost = self._input_cost(item)
            if cost > token_limit:
                raise EmbeddingProviderError(
                    "One input exceeds the embedding batch budget.",
                    code="provider_context_limit",
                )
            if batch and (len(batch) >= input_limit or tokens + cost > token_limit):
                yield batch, tokens
                batch, tokens = [], 0
            batch.append(item)
            tokens += cost
        if batch:
            yield batch, tokens

    def _provider_batch(
        self, request: EmbeddingRequest, tokens: int
    ) -> list[Embedding]:
        with (
            self._quota.acquire(
                tokens,
                document=request.purpose == "document",
                model=request.model,
            ) as usage,
            demo_provider_call("embedding", embedding_tokens=tokens),
        ):
            embed_with_usage = getattr(type(self._provider), "embed_with_usage", None)
            if embed_with_usage is None:
                return self._provider.embed(request)
            embeddings, reported = embed_with_usage(self._provider, request)
            usage.actual_input_tokens = reported
            return embeddings

    @staticmethod
    def _create_provider(settings: Settings) -> EmbeddingProvider:
        provider_name = settings.embedding_provider.strip().lower()
        key = settings.embedding_api_key or settings.llm_api_key
        if provider_name == "openai":
            from app.services.embeddings.providers.openai import OpenAIEmbeddingProvider

            return OpenAIEmbeddingProvider(
                api_key=key,
                model=settings.embedding_model,
                output_dimensionality=settings.embedding_dimensions,
                timeout_seconds=settings.embedding_timeout_seconds,
            )
        elif provider_name == "gemini":
            from app.services.embeddings.providers.gemini import GeminiEmbeddingProvider

            return GeminiEmbeddingProvider(
                api_key=key,
                model=settings.embedding_model,
                output_dimensionality=settings.embedding_dimensions,
                timeout_seconds=settings.embedding_timeout_seconds,
            )
        elif provider_name == "local_onnx":
            from app.services.embeddings.providers.local_onnx import (
                LocalOnnxEmbeddingProvider,
            )

            return LocalOnnxEmbeddingProvider(
                model_directory=settings.embedding_local_model_directory,
                model=settings.embedding_model,
                dimensions=settings.embedding_dimensions,
                cpu_threads=settings.embedding_local_cpu_threads,
            )
        raise AppException(
            f"Unsupported embedding provider: {provider_name}",
            code="unsupported_embedding_provider",
            status_code=500,
        )
