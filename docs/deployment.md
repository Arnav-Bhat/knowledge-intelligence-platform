# KIP v2.0.0 deployment

The reference installation runs React and FastAPI on one host. During local development Vite proxies API calls to the backend. FastAPI serves the production React build from the same origin when `frontend-web/dist/index.html` exists.

## Windows development

From the repository root with Python 3.12 and Node.js 22 installed:

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -e ".[dev]"
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
npm ci --prefix frontend-web
.\scripts\start-dev.ps1
```

Set provider credentials in the existing or newly copied `.env`. The script uses a loopback backend, validates the new process's readiness and runs Vite on port 5173. Use [the Vite UI](http://127.0.0.1:5173/) and [FastAPI's schema explorer](http://127.0.0.1:8000/docs). Keep the React and API origin host consistent during development so the browser can replay the workspace session.

The launcher defaults to `local` and honors `local_extended` in the process environment or root `.env`. The process environment takes precedence. From the same PowerShell session, set `$env:DEPLOYMENT_PROFILE = 'local_extended'` before running the launcher to select the larger ceilings. Omit `RETRIEVAL_DEFAULT_THRESHOLD` to leave the optional distance filter unset. An empty assignment for that numeric setting prevents settings validation.

## Same-origin build

The following POSIX commands express the same build and loopback launch used by the application and container. The Windows startup script remains the reference developer path.

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -e ".[dev]"
test -f .env || cp .env.example .env
npm ci --prefix frontend-web
npm run build --prefix frontend-web
PYTHONPATH=backend DEPLOYMENT_PROFILE=local ALLOW_LOCAL_PROVISIONING=true \
  python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-proxy-headers
```

The React application then opens at [port 8000](http://127.0.0.1:8000/). On Windows, run the same npm commands and set `$env:PYTHONPATH = "backend"`, `$env:DEPLOYMENT_PROFILE = "local"` and `$env:ALLOW_LOCAL_PROVISIONING = "true"` before the equivalent Uvicorn command using `.venv\Scripts\python.exe`.

## Provider and application settings

[The example environment file](../.env.example) is the opt-in application template. Backend code defaults apply without it. Set the runtime environment before starting FastAPI and restart it to pick up changes.

| Variable | Template or backend default | Accepted values and effect |
| --- | --- | --- |
| `ENVIRONMENT`, `DEBUG`, `LOG_LEVEL` | `development`, `false`, `INFO` | Set production environment and keep debug off on a hosted service. |
| `LLM_PROVIDER`, `LLM_MODEL` | Template and Render use `gemini`, `gemini-3.5-flash-lite`. Backend uses `openai`, `gpt-4o-mini`. | Select a configured Gemini or OpenAI generation model. |
| `LLM_API_KEY` | Blank | Server-side provider access credential. |
| `EMBEDDING_PROVIDER`, `EMBEDDING_MODEL`, `EMBEDDING_DIMENSIONS` | Template and Render use `gemini`, `gemini-embedding-2`, `768`. Backend uses `openai`, `text-embedding-3-small`, `768`. | `gemini`, `openai`, or `local_onnx`. Dimension and model must match the selected embedding space and index. |
| `EMBEDDING_API_KEY` | Blank | Separate remote embedding credential. Blank falls back to `LLM_API_KEY`. Supply a separate credential when providers differ. |
| `EMBEDDING_REQUESTS_PER_MINUTE`, `EMBEDDING_TOKENS_PER_MINUTE`, `EMBEDDING_REQUESTS_PER_DAY` | `0` | Optional nonnegative local rolling quota limits. Zero lets the provider enforce its limit for that window. |
| `EMBEDDING_QUOTA_PROJECT`, `EMBEDDING_CONCURRENCY` | Blank, `4` | Non-secret project grouping for durable reservations. Concurrency is at least 2 and reserves access for interactive work. |
| `EMBEDDING_BATCH_MAX_INPUTS`, `EMBEDDING_BATCH_MAX_TOKENS`, `EMBEDDING_MAX_INPUT_TOKENS` | `64`, `30000`, `8192` | Batch caps and per-input token budget. |
| `EMBEDDING_PERSISTENT_CACHE_ENTRIES`, `EMBEDDING_PERSISTENT_CACHE_BYTES` | `8192`, `67108864` | Workspace-scoped cached embeddings. A zero bound disables persistent caching. |
| `VECTOR_STORE_PROVIDER` | `chroma` locally, `qdrant` in the Render template. | Select Chroma or Qdrant. |
| `VECTOR_STORE_COLLECTION`, `VECTOR_STORE_PERSIST_DIRECTORY` | `knowledge_base`, `./.chroma_data` | Chroma base collection and persistent location. An empty directory value selects ephemeral Chroma. |
| `QDRANT_URL`, `QDRANT_API_KEY`, `QDRANT_COLLECTION`, `QDRANT_TIMEOUT_SECONDS` | Blank connection values, `knowledge_base`, `10` | Qdrant endpoint, service credential, base collection and timeout. |
| `DEPLOYMENT_PROFILE` | `cloud` in backend, local in reference launcher | `cloud`, `local`, `local_extended`. `extended_local` is accepted as an alias. |
| `WORKSPACE_DB_PATH`, `DOCUMENT_STORAGE_DIR` | `./.data/kip_workspaces.db`, `./.data/document_store` | SQLite state and retained source storage. |
| `WORKSPACE_AUTH_ENFORCE`, `ALLOW_LOCAL_PROVISIONING`, `ADMIN_API_KEY` | `true`, `false`, blank | Keep workspace authentication enabled. Provisioning requires the administrator key or eligible loopback-only local configuration. |
| `ENABLE_DIRECT_LLM_ENDPOINT` | `false` | Optional administrator-only direct generation bypass. |
| `FEEDBACK_WEBHOOK_URL`, `FEEDBACK_WEBHOOK_TOKEN`, `FEEDBACK_TRANSPORT_METHOD` | Blank URL/token, `POST` | Optional external feedback. Configure HTTPS and a destination that returns `OK`. Legacy GET puts the token and feedback in the URL query and is intended for the older receiver only. |

SQLite, source extraction, lexical indexes, deterministic analytics, Chroma and installed ONNX inference can run locally. Gemini and OpenAI inference, cloud Qdrant, and remote feedback require network access and service availability. The normal test suite and browser fixture use deterministic providers.

## Storage and recovery

| Profile | Per-file upload | Workspace source bytes | Documents | Chunks | Default free-disk floor |
| --- | ---: | ---: | ---: | ---: | ---: |
| `cloud` | 10 MiB | 50 MiB | 50 | 5,000 | 128 MiB |
| `local` | 100 MiB | 1 GiB | 200 | 20,000 | 512 MiB |
| `local_extended` | 250 MiB | 10 GiB | 2,000 | 200,000 | 1 GiB |

Explicit `MAX_UPLOAD_BYTES`, `MAX_WORKSPACE_BYTES`, `MAX_DOCUMENTS_PER_WORKSPACE` and `MAX_CHUNKS_PER_WORKSPACE` reduce profile ceilings. `MINIMUM_FREE_DISK_BYTES` overrides the floor. `MAX_RETAINED_VERSIONS` defaults to 5. Settings and `GET /api/v1/storage/capacity` present the deployed profile, retained bytes, reservations and relevant cleanup details. Extended ceilings describe configuration. [Validation scope](Benchmarking.md)

For backup, stop the service and copy the SQLite database and its state, source directory and compatible Chroma collection together. Back up remote Qdrant separately. Store workspace recovery files as credentials. A recovery file reconnects to persisted data and cannot restore missing storage. Run one backend process against the reference local installation. Within that process the executor, locks and caches coordinate bounded work.

## Local embedding setup and index migration

[Download and verify the pinned BGE model and tokenizer](../evaluation/LOCAL_EMBEDDINGS.md#optional-local-embedding-benchmark), then install the optional CPU packages `onnxruntime` and `tokenizers`. Use the server settings below with the downloaded assets:

```dotenv
EMBEDDING_PROVIDER=local_onnx
EMBEDDING_MODEL=BAAI/bge-small-en-v1.5
EMBEDDING_DIMENSIONS=384
EMBEDDING_LOCAL_MODEL_DIRECTORY=./.data/models/bge-small-en-v1.5
EMBEDDING_LOCAL_CPU_THREADS=2
EMBEDDING_CACHE_REVISION=c5ac6c397e27c80e0229ec647987f2e553fc0ba9
```

This switch is deployment-wide. Keep a backup and choose a distinct collection when changing providers, model revisions, or dimensions. Configure the new provider and collection, restart and reindex each workspace from its retained sources with the workspace's own credentials. Check searches against the new collection before retiring an earlier one. Records with unavailable original sources cannot be reindexed from the UI alone.

For a compatible published generation with missing SQLite passages or outlines, use the authenticated [derived-index rebuild route](API-Reference.md#documents-and-persistent-ingestion). It reconstructs from published passages without submitting an embedding request. A missing generation or incomplete vector payload requires normal reindexing or the original file.

## PDF OCR and extraction

Place `pdftoppm` (Poppler), `tesseract` and the appropriate trained language data on the server before enabling OCR on an upload. The batch API defaults to ordinary embedded-text extraction. A scanned PDF requiring OCR reports an actionable extraction issue when binaries or text are unavailable. OCR preserves page references, runs under bounded extraction, and depends on scan quality and installed languages. PDF unlock material is supplied only for authorized files and used transiently.

## Container and hosting

`docker build -f docker/Dockerfile -t kip:2.0.0 .` describes the multi-stage Node/Python build. The image serves the built React bundle under Uvicorn, defaults to the cloud profile, and listens on `PORT` or 8000. Provide credentials through the runtime environment, use HTTPS and persistent writable storage for SQLite, retained sources and any local vectors, and keep local provisioning disabled on shared installations. The free-tier blueprint uses Qdrant and Gemini. Free Render instances can sleep, and their local storage does not survive replacement. Use [current status](CURRENT_STATUS.md) for the scope of verified deployment checks.

`GET /health` measures liveness, and `GET /ready` reports application-level readiness. Workspace recovery, a synthetic upload and an evidence-producing query are separate application checks.

## Public demo on Render Free

Build React and serve `frontend-web/dist` from the same FastAPI origin. Keep one Uvicorn worker, the existing Gemini and Qdrant configuration, and workspace authentication enabled. In the existing Render service, add or confirm these values. The origin must match the browser URL exactly, with no trailing slash.

```dotenv
PUBLIC_DEMO_ENABLED=true
PUBLIC_DEMO_ORIGIN=https://kip-api-no1h.onrender.com
PUBLIC_DEMO_RENDER_EDGE=true
DEPLOYMENT_PROFILE=cloud
WORKSPACE_AUTH_ENFORCE=true
ALLOW_LOCAL_PROVISIONING=false
```

`PUBLIC_DEMO_RENDER_EDGE` uses the managed edge's `CF-Connecting-IP` only on the direct `onrender.com` deployment. Keep it `false` for direct local development and deployments without that trusted edge. On Render, confirm different clients receive distinct IP limits and clients cannot set their own trusted IP header before opening access. For local Vite development use `PUBLIC_DEMO_ORIGIN=http://127.0.0.1:5173` with the local profile. The public switch defaults to `false`. [Render web services](https://render.com/docs/web-services)

Defaults allow eight active demos, 30 minutes per demo, three starts per IP per hour and twelve starts per service per hour. An authenticated guest can make 120 requests a minute, with 240 per IP. Each workspace supports six documents, 256 chunks, 256 KiB per upload and 1 MiB of retained sources. Guest batch uploads accept TXT, MD and CSV. Named workspaces retain their existing formats, document controls and recovery files. The same worker processes the sample batch and visitor uploads. See [`.env.example`](../.env.example) for the optional adjustments.

The demo shares a pool of 80 generation calls, 160 embedding calls, and 150,000 estimated embedding input tokens per UTC day. It runs one guest generation call at a time and caps output at 768 tokens per call. A quota error appears when the app or Gemini rejects a request. SQLite budgets survive process restarts with intact storage. On Render Free, a filesystem reset also resets the app counters. Keep the Gemini project on its Free tier so upstream quotas still apply across resets. [Gemini rate limits](https://ai.google.dev/gemini-api/docs/rate-limits)

A valid browser session restores its workspace. After expiry or a Free filesystem reset, visitors can start a fresh sample workspace. Temporary guest files and sessions are cleared after expiry when the service is awake, with a short grace period for in-flight work. The worker removes only expired guest-marked vectors from the configured collection, including guest vectors left by a local filesystem reset. Keep the demo origin configured while draining an existing deployment if you turn the demo off. [Render Free limits](https://render.com/docs/free)

## Legacy Streamlit client

For existing workflows, install development dependencies, set `KIP_API_BASE_URL` to your backend origin and run `python -m streamlit run frontend/app.py`. Set the backend URL in Streamlit's hosting configuration when deploying that client separately. Mainline v2.0 functionality is in React. [Historical v1.3 deployment guide](https://github.com/ArnavLegends/knowledge-intelligence-platform/blob/61c38f1/docs/deployment.md)
