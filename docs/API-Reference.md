# KIP v2.0.0 API reference

FastAPI serves the interactive schema at [`/docs`](http://127.0.0.1:8000/docs) and JSON at [`/openapi.json`](http://127.0.0.1:8000/openapi.json). Paths in the tables are relative to `/api/v1` unless shown with a leading version or identified as health endpoints.

## Workspaces and browser access

Workspace data requests require `X-KIP-Workspace-ID` and an authorized credential. API clients use `X-KIP-Workspace-Token` or `Authorization: Bearer <workspace-token>`. A same-origin browser can use an already authorized `kip_browser_session` HTTP-only cookie and still sends the workspace ID. The ID is an identifier with 8–128 letters, digits, hyphens or underscores. Administrative calls use `X-KIP-Admin-Key` or an administrative bearer key.

| Method and path | Request and result |
| --- | --- |
| `POST /workspaces` | Admin. JSON `{"name":"Sample Library"}`, optional `workspace_id`. Returns metadata and the provisioned token. |
| `POST /workspaces/local` | Same provision payload. Enabled by configuration for eligible loopback deployments and requests. Grants browser access when provisioned. |
| `POST /workspaces/demo` | Public only with the demo enabled and a matching `Origin`. Uses an existing valid guest session or creates an isolated sample workspace. Returns workspace metadata and `demo_expires_at` as Unix seconds. Access uses the HTTP-only browser cookie. The response contains no workspace token. |
| `GET /workspaces` | Admin list of registered workspaces. |
| `POST /workspaces/{workspace_id}/revoke` | Admin revokes access. Workspace data is retained. |
| `GET /workspaces/session` | Returns the current browser's accessible workspaces. |
| `POST /workspaces/session` | Connects the browser to the workspace in the authenticated headers. |
| `PATCH /workspaces/session` | Updates the selected workspace's label with JSON `{"name":"New label"}`. |
| `DELETE /workspaces/session` | Disconnects the browser from the authenticated workspace, returning 204. |
| `POST /workspaces/recovery` | Returns authorized recovery JSON containing `workspace_id`, `name` and `token`. Keep the file confidential. |
| `GET /workspaces/history/{kind}` | Lists legacy or report history with `kind` of `chat` or `agent`. |
| `PUT /workspaces/history/{kind}/{entry_id}` | Stores the JSON history entry. Returns 204. |

Guest sessions use the same workspace ID header and browser access checks. A stale guest request returns `401 demo_expired`. Launch a new demo to reload the sample corpus. Guests have no recovery-token export and use the batch endpoint for TXT, MD and CSV uploads. Demo admission or AI budgets can return `429 demo_limit_reached` with `Retry-After`. [Demo configuration and limits](deployment.md#public-demo-on-render-free)

## Conversations

| Method and path | Request and result |
| --- | --- |
| `GET /conversations` | Full entries with optional `offset`. |
| `GET /conversations/summaries` | Compact summary page. `limit` 1–50, default 25, and `offset` default 0. |
| `POST /conversations/summaries` | Same pagination plus JSON `{"search":"library plan"}`. Pages return `conversations` and `next_offset`. |
| `POST /conversations` | Creates with a `title` of up to 120 characters. Returns 201 and the conversation. |
| `GET /conversations/{conversation_id}` | Restores a conversation and its saved turns. |
| `PATCH /conversations/{conversation_id}` | Renames the conversation with `{"title":"New title"}`. |
| `DELETE /conversations/{conversation_id}` | Deletes the thread and returns 204. |
| `POST /conversations/{conversation_id}/turns` | Adds or replaces a turn and returns the updated conversation. Supports JSON and SSE. |
| `POST /conversations/{conversation_id}/turns/{turn_id}/feedback` | Stores structured feedback with `category` and optional `comment`, returning the updated conversation. |

A turn request uses `message` (1–4,000 characters), optional `document_ids`, `profile` (`quick`, `intelligent` or `deep`), and optional `replace_turn_id`. Replacing a turn regenerates from the preceding history. Omitted or null `document_ids` selects the live corpus. An explicit list restricts scope to its surviving authorized documents, and an empty list leaves an empty scope.

```json
{"message":"Which two documents best explain the maintenance plan?","profile":"intelligent"}
```

Use `Accept: text/event-stream` for progress phases. Each `progress` event holds a `phase` such as `classifying` or `collecting_evidence`, and a `complete` event carries the saved conversation. A stream error can carry a sanitized `status` and `message` after HTTP headers have been sent. Keepalive comments support periods without new phase events. Browser abort cooperates with the worker and cannot necessarily halt a provider's active request.

## Documents and persistent ingestion

| Method and path | Request and result |
| --- | --- |
| `POST /documents` | Synchronous multipart upload with `file`. Returns the document response and indexed chunk count. |
| `GET /documents` | Authorized inventory array. `limit` 1–200, default 100. Supports `offset`, `search` and `file_type`. |
| `GET /documents/{document_id}/preview` | Authorized preview of the deployed source. |
| `POST /documents/{document_id}/replace` | Multipart `file` replacement. The current version remains live until successful publication. |
| `GET /documents/{document_id}/versions` | Lists version metadata for a document. |
| `POST /documents/{document_id}/reindex` | Rebuilds the searchable index for the current retained source. |
| `POST /documents/{document_id}/rebuild-derived` | Rebuilds derived passage and outline data from a supported published index. |
| `POST /workspaces/{workspace_id}/reindex` | Reindexes active documents in the authenticated workspace. The path and authorized workspace must match. |
| `DELETE /documents/{document_id}` | Deletes the document and its retained versions. The React bulk action calls this route for each selected ID. |
| `DELETE /documents/{document_id}/versions/{version_id}` | Removes an eligible retained historical version. |
| `POST /ingestion/batches` | Multipart repeated `files`, optional `ocr` (default false), `ocr_language` (default `eng`) and `include_notes` (default true). Returns 202 with batch status. |
| `GET /ingestion/batches` | Lists batches. `limit` 1–100, default 10, with `offset` default 0. |
| `GET /ingestion/batches/{batch_id}` | Reads current per-file state and progress. |
| `POST /ingestion/batches/{batch_id}/{action}` | `pause`, `resume`, `cancel`, `retry` or `discard`, with optional `{"file_ids":["file-id"]}`. |
| `POST /ingestion/batches/{batch_id}/files/{file_id}/password` | Supplies `{"password":"<authorized-password>"}` transiently for an eligible PDF job. |
| `GET /storage/capacity` | Reads effective profile, storage limits and use, quota state and derived index status. |
| `POST /storage/cleanup` | Removes eligible abandoned temporary or stale derived resources. |

Jobs can move through `queued`, `validating`, `parsing`, `ready_for_analytics`, `awaiting_embeddings`, `embedding` and `indexing`. Pauses include `paused_by_quota`, `paused_by_user`, `retry_scheduled` and `awaiting_authorized_password`. Terminal states include `indexed`, `partially_extracted`, `cancelled` and `failed_permanently`. Poll the batch for progress and the next attempt time. Persistent leases and checkpoints permit continued work at restart.

## Retrieval, agents and analytics

| Method and path | Request and result |
| --- | --- |
| `POST /retrieval/search` | `query`, optional `top_k`, `threshold`, `document_id` and `filters`. Returns `{"results":[...]}`. |
| `POST /rag/answer` | `query`, optional `top_k`, `threshold` and `document_ids`. Returns `answer`, `sources`, timings and execution evidence. |
| `POST /agents/run` | `task`, optional `mode`, `profile`, `document_ids`, `summary_style`, `analytics_only` and `max_steps`. Returns an agent report, evidence, trace and coverage. |
| `GET /analytics/datasets` | Lists eligible datasets using `limit` 1–200, default 100, and `offset`. |
| `POST /analytics/run` | Typed dataset operation with `document_id`, `operation` and operation-specific columns, filters or sheet. Returns calculated values, row scope and warnings. |
| `POST /llm/generate` | Administrator-only when enabled. Accepts `messages` containing `role` and `content`, plus optional generation settings. |

Agent modes include `agentic_research`, `multi_doc_comparison`, `contradiction_analysis`, `evidence_brief`, `document_summary`, `document_assessment`, `corpus_overview` and `factual_qa`. Agent profiles are `quick`, `intelligent` and `deep_research`. A typical structured calculation uses an eligible CSV, TSV or XLSX dataset.

```json
{"document_id":"sample-dataset-id","operation":"aggregate","column":"revenue","op":"sum"}
```

Analytics operations also include `inspect`, `describe`, `group_by`, `correlation`, `filter`, `period_comparison`, `top_n`, `duplicates` and `quality`. A response includes a `calculation_id`, row count and scope, values, result rows and warnings. A valid evidence reference identifies supplied evidence and still warrants checking the claim itself.

## Feedback, capabilities and health

| Method and path | Behavior |
| --- | --- |
| `POST /feedback` | Optional external feedback. JSON `category` and `message` of at most 30 words, plus optional public `workspace_id`. Categories include `Bug`, `Incorrect Answer`, `Retrieval`, `UX`, `Performance`, `Improvement Idea` and `Other`. |
| `GET /capabilities` | Public safe settings summary with application version, active profile, supported formats and provider and limit identifiers. |
| `GET /health` (root) | Health response `{"status":"healthy"}`. |
| `GET /ready` (root) | Application readiness `{"status":"ready"}` with optional local launcher identity. |

## Error handling

Invalid inputs or identifiers can produce 400 or 422. Missing or invalid workspace credentials produce 401 or 403. An unavailable resource produces 404. Conflicting writes can produce 409, limits can produce 413 and provider quotas can produce 429 with `Retry-After` when known. Provider, saturation and timeout paths can return 502, 503 or 504. The application error handlers return an `error` object with `code` and `message`. FastAPI request validation can return `detail`. Use the status and code to decide whether to retry or repair the request.

See the [deployment guide](deployment.md#provider-and-application-settings) for configuration, optional OCR binaries and index migration.
