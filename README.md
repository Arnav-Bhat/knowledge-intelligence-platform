# Knowledge Intelligence Platform (KIP)

KIP is a workspace for asking questions across documents, comparing evidence, and calculating from spreadsheets. Answers link to the passages they cite and show how much of the selected corpus was examined. Calculations identify the source data and operations used.

![KIP v2.0.0](https://img.shields.io/badge/KIP-2.0.0-145a7b)
[![CI on main](https://github.com/ArnavLegends/knowledge-intelligence-platform/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/ArnavLegends/knowledge-intelligence-platform/actions/workflows/ci.yml?query=branch%3Amain)
![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776ab?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![React and TypeScript](https://img.shields.io/badge/React-TypeScript-3178c6?logo=react&logoColor=white)
[![MIT license](https://img.shields.io/badge/License-MIT-247a48)](LICENSE)

[Quickstart](#quickstart) · [Application screens](#application-screens) · [Architecture](#architecture) · [Research and evaluation](#research-and-evaluation) · [Documentation](#documentation)

[![KIP overview with indexed documents and knowledge activity](docs/assets/release/overview.webp)](docs/DEMO_GUIDE.md#screenshots)

- **Knowledge Chat and Agent Studio** support cited answers, follow-up questions, and comparisons across selected documents.
- **Document Library** tracks ingestion progress and preserves source versions in authorized workspaces.
- **Data Intelligence** runs deterministic calculations on CSV, TSV, and XLSX files and exports the results.

## What KIP does

On an installation with the public demo enabled, choose **Launch Free Demo** to explore all six modules in a browser-authenticated guest workspace. The fictional shuttle corpus includes two reports for cited questions and workflows and a CSV for deterministic analytics. Use public or synthetic uploads. Guest sessions expire, and a hosting reset returns you to a fresh sample workspace. [Public demo deployment](docs/deployment.md#public-demo-on-render-free)

A search engine can retrieve good passages while missing most of the documents relevant to a comparison. A chat interface can make that discrepancy hard to see. KIP records which documents were available, selected, covered, represented in synthesis, and cited. For spreadsheet questions it also records the operations and data used to calculate the answer.

The React client uses a FastAPI backend, SQLite, retained source files, and a Chroma or Qdrant vector index. [Configuration and deployment](#configuration-and-deployment) · [Limits and maintenance](#limits-and-maintenance)

KIP started as a retrieval and evidence-grounded generation research project. The v1.x work established reproducible dense retrieval, in-process caching, workspace isolation and provenance. Version 2.0.0 adds persistent conversations and jobs, corpus-level intelligence, reproducible analytics and a React interface. The [release notes](docs/RELEASE_NOTES_V2.0.0.md) record the release state. Stable publication begins the [feature freeze](docs/Maintenance-Policy.md).

The first implementation paired a FastAPI retrieval API with a Streamlit client. The v1.2 research cycle applied decision thresholds to retrieval experiments. v1.3 focused on latency and concurrency. v1.4 hardened authentication, tenant isolation and retained document lifecycle. The v2.0 branch made those pieces observable and usable through one interface. [Engineering history](docs/PROJECT_HISTORY.md)

| Subsystem | Capabilities |
| --- | --- |
| Overview | Current corpus inventory, indexing activity, storage status and entry points to analysis. |
| Knowledge Chat | Persistent scoped conversations, grounded answers, follow-ups, corpus assessment and ranking, citations and expandable execution coverage. |
| Agent Studio | Bounded research, comparison, contradiction analysis, evidence briefs, summaries and corpus overview with Quick, Intelligent and Deep profiles. |
| Document Library | Batch upload, queue and retry controls, explicit OCR, previews, retained versions, replacement, reindexing and confirmed single or bulk deletion. |
| Data Intelligence | Dataset and sheet inspection, filtering, deterministic aggregation and grouping, trends, charts, calculation records and export. |
| Settings & System | Authorized workspace switching, recovery, rename and disconnect, with effective capacity, API status and theme settings. |

## Architecture

```mermaid
flowchart TD
    Browser["React / TypeScript / Vite"] --> API["FastAPI · workspace authorization"]
    API --> Jobs["Ingestion: durable queue and checkpoints"]
    API --> Chat["Chat routing / Agent Studio"]
    API --> Analytics["Deterministic analytics"]
    Jobs --> Sources["Retained source files"]
    Jobs --> SQLite["SQLite: versions, jobs, outlines, passages and conversations"]
    Jobs --> Embedding["Gemini / OpenAI / local ONNX embeddings"]
    Embedding --> Vectors["Chroma or Qdrant"]
    Chat --> SQLite
    Chat --> Vectors
    Chat --> Model["Gemini or OpenAI generation"]
    Analytics --> Sources
```

**Ingestion.** The queue checks workspace and disk capacity, retains the file, extracts text with locators, chunks it, and stages vectors. The generation becomes searchable at SQLite publication. The lexical passages and reusable outlines are built from that generation. SQLite-backed job state, leases, quota windows, and checkpoints let retriable work resume after restart. A replacement keeps the prior searchable generation available until publication.

**Intelligence.** Chat resolves the current workspace inventory, explicit selections and earlier substantive answers before routing. Factual questions retrieve relevant passages. Corpus assessments apply criteria to authorized document outlines and supporting evidence, disclose incomplete coverage and can resume bounded work. Follow-ups reuse valid references and resolve current evidence where relevant. Execution explanations read an earlier run's record. Output constraints such as a two-line format travel alongside the intent.

**Evidence.** Dense similarity search is paired with workspace- and generation-scoped lexical passage lookup for exact identifiers. Bounded Agent Studio workflows use structured actions, profiles and an evidence ledger. Citation references are checked against supplied evidence and source locators when available. Comparing a reference with the evidence does not establish that every generated claim is semantically supported. [System architecture](docs/Architecture.md) · [Agent architecture](docs/Agent-Architecture.md)

**Analytics.** Data Intelligence reads authorized retained CSV, TSV and XLSX files. It applies typed operations and renders calculated values or charts. The bounded parsed-data cache keys data by source version and worksheet. Eligible files can be analyzed while awaiting embeddings. JSON is supported as a searchable document format.

**Workspace lifecycle.** The server authenticates access tokens and browser sessions, then scopes metadata, source reads, indexes and history to the resolved workspace. Recovery credentials restore access to the existing workspace. Removing a document changes current evidence eligibility. [Workspace and deletion behavior](docs/Architecture.md#workspace-lifecycle-and-deletion)

| Format | Extraction and use |
| --- | --- |
| TXT, Markdown | UTF-8 text, including Markdown in linear form. |
| PDF | Embedded text with page provenance. Optional OCR for scanned pages requires Poppler and Tesseract. Authorized PDF passwords are transient. |
| DOCX, PPTX | Word text and supported presentation text including selected notes. Embedded media and some layout structures have limited extraction. |
| CSV, TSV, XLSX | Searchable text and deterministic tabular operations. XLSX reads cached cell values without evaluating formulas. Analytics discloses applicable worksheet, row and column bounds. |
| JSON | Bounded textual extraction for indexing and retrieval. |

### Technology and repository layout

| Location | Responsibility |
| --- | --- |
| [`frontend-web/`](frontend-web) | React, TypeScript, Vite, TanStack Query, Recharts and Mermaid. |
| [`backend/app/`](backend/app) | FastAPI, Pydantic, SQLite, Chroma and Qdrant, provider adapters, pandas and openpyxl. |
| [`frontend/`](frontend) | Legacy Streamlit client. |
| [`tests/`](tests) and [`frontend-web/e2e/`](frontend-web/e2e) | Backend regression and isolated Playwright production-browser scenarios. |
| [`benchmarks/`](benchmarks), [`research/`](research) and [`paper/`](paper) | Frozen benchmark inputs and results, research records, and unpublished paper material. |
| [`evaluation/`](evaluation) and [`docs/`](docs) | Auditors and engineering benchmark runners, architecture, operation, and release evidence. |

## Application screens

The Overview above shows indexed documents, workspace totals and recent activity. The other five screens below were captured from the production build against synthetic browser fixtures.

### Knowledge Chat

Trace a factual answer to its source, then ask why the search covered that scope.

![Knowledge Chat with a cited answer and a follow-up](docs/assets/release/chat.webp)

### Agent Studio

Run a bounded workflow on a selected corpus and inspect its report, trace and citation map.

![Agent Studio report covering six synthetic documents](docs/assets/release/agent-studio.webp)

### Data Intelligence

Calculate from retained data and inspect the computed rows and chart.

![Data Intelligence quarterly comparison and chart](docs/assets/release/data-intelligence.webp)

### Document Library

Track ingestion and work with indexed documents, source versions and deletion.

![Document Library processing queue and indexed inventory](docs/assets/release/library.webp)

### Settings & System

Inspect the effective profile and provider configuration. Workspace menus expose access and recovery actions.

![Settings and System in the light theme](docs/assets/release/settings.webp)

[Walkthrough, workspace controls and mobile captures](docs/DEMO_GUIDE.md#screenshots)

## Quickstart

Use Python 3.12 and Node.js 22 for the reference setup. Create a configuration file on a fresh install and keep the existing file on upgrades.

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -e ".[dev]"
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
npm ci --prefix frontend-web
.\scripts\start-dev.ps1
```

Set the appropriate server-side keys in `.env` before using live generation or remote embeddings. Open the [React development UI](http://127.0.0.1:5173/) and use the [local API reference](http://127.0.0.1:8000/docs) for interactive API schemas. The development UI proxies API calls to FastAPI. The deployment guide gives [same-origin serving and POSIX setup](docs/deployment.md#same-origin-build) and the [legacy Streamlit startup](docs/deployment.md#legacy-streamlit-client).

To choose the extended local profile on Windows, set `$env:DEPLOYMENT_PROFILE = 'local_extended'` before launch or put `DEPLOYMENT_PROFILE=local_extended` in `.env`. The launcher uses the conservative local profile by default.

## Configuration and deployment

| Setting | Fresh local setup |
| --- | --- |
| `LLM_PROVIDER`, `LLM_MODEL`, `LLM_API_KEY` | The example selects Gemini with `gemini-3.5-flash-lite` and a blank credential. OpenAI is available with an OpenAI model and key. |
| `EMBEDDING_PROVIDER`, `EMBEDDING_MODEL`, `EMBEDDING_DIMENSIONS` | The example uses Gemini `gemini-embedding-2` with 768 dimensions. OpenAI and opt-in local CPU ONNX embeddings are supported. Changing embedding spaces requires separate collections and reindexing retained sources. |
| `VECTOR_STORE_PROVIDER` | Local reference uses persistent Chroma. Qdrant requires a compatible collection and a server URL, plus an API key for authenticated instances. |
| `WORKSPACE_DB_PATH`, `DOCUMENT_STORAGE_DIR`, `VECTOR_STORE_PERSIST_DIRECTORY` | Preserve the SQLite database, retained sources and local Chroma directory together when moving or backing up a deployment. |
| `DEPLOYMENT_PROFILE` | `cloud`, `local` or `local_extended`. The backend reports active effective limits. |

| Profile | Upload ceiling | Retained source quota | Documents | Indexed chunks |
| --- | ---: | ---: | ---: | ---: |
| Cloud | 10 MiB | 50 MiB | 50 | 5,000 |
| Local | 100 MiB | 1 GiB | 200 | 20,000 |
| Local extended | 250 MiB | 10 GiB | 2,000 | 200,000 |

The table lists configured maximums. Uploads can also be limited by retained versions, pending reservations, available disk space, extraction ceilings and administrator overrides. Extended ceilings are only partially exercised in controlled benchmarks.

FastAPI can serve the built React bundle and API from one origin. The Dockerfile and Render blueprint describe a hosted configuration. Render's free local filesystem is ephemeral, including SQLite and source files even when Qdrant is remote. Remote models can rate-limit or become unavailable. Persistent single-host storage is the reference for keeping workspaces through restarts. [Deployment and storage guide](docs/deployment.md)

## Research and evaluation

The original question was whether a dense embedding search could better discriminate among related technical documents without sacrificing interactive latency or multi-concept retrieval. The experiments used frozen corpora and labeled queries, changed one treatment at a time, and recorded reciprocal rank, hits within the first results, category effects and latency. The asymmetric formatting pilot used 18 documents and 25 cases. Both runs achieved **0.9133 MRR**. The expanded control and treatments used 50 documents and 80 cases.

| Expanded dense control | Value |
| --- | ---: |
| MRR | 0.7623 |
| Hit@1 / Hit@3 / Hit@5 | 0.6875 / 0.8375 / 0.8750 |
| Retrieval P95 | 643 ms |

The expanded study targeted 0.8200 overall MRR, with a P95 latency budget and preserved multi-concept performance. Reranking reached 0.7762 MRR and regressed on latency and multi-concept queries. Broad BM25+dense fusion reached 0.7094 MRR, with the largest losses among paraphrases. Sentence-boundary chunking improved some boundary queries and reduced overall MRR to 0.7471. Context optimization reduced input size and omitted relevant evidence in some cases, for 0.7542 MRR. The dense baseline was retained. Smaller, diagnostic engineering tasks later led to opt-in exact identifier retrieval, durable ingestion and corpus coverage reporting. The independent-corpus protocol remains a draft without results. The paper material is unpublished. [Frozen baseline](benchmarks/kip_v1_2_expanded_baseline_20261014_112147.json) · [Research synthesis](docs/evaluation/v1.2_research_synthesis.md) · [Paper records](paper/README.md)

Current engineering measurements use different workloads. A synthetic SQLite text index retrieved all 11 tested identifiers over 200,000 passages. On the 20-document scripted corpus fixture, ready outlines increased unique citation coverage from 6 to 20 and eliminated 6 per-document vector calls. Measured time on that fixture rose from 1.85 to 2.89 ms. These measurements concern lookup and orchestration. [Benchmark conditions and limitations](docs/Benchmarking.md)

### Latest local acceptance

**552 backend tests** and **six production Chrome scenarios** passed. Ruff lint and format, frontend typecheck, lint and build, and the seven-artifact historical audit also passed. The browser suite exercised real FastAPI, SQLite, Chroma and the built React bundle with deterministic providers. One separate live Gemini ranking represented six synthetic documents and returned two starred lines with two citations. The isolated Windows launcher reported the extended profile through the Vite proxy. [Acceptance and publication status](docs/CURRENT_STATUS.md)

Run deterministic verification from the repository root with your virtual environment's Python:

```text
python -m ruff check .
python -m ruff format --check .
python -m pytest -q
python -m evaluation.validate_benchmark_metrics
npm run typecheck --prefix frontend-web
npm run lint --prefix frontend-web
npm run build --prefix frontend-web
cd frontend-web
npx playwright install chromium
npm run test:e2e
```

The browser suite uses the production frontend and an isolated backend with scripted provider fixtures. See [current status](docs/CURRENT_STATUS.md) for acceptance and optional-provider evidence.

## Limits and maintenance

- Remote generation depends on credentials, quotas and provider availability. Local ONNX can remove the remote embedding dependency, and has a measured English retrieval advantage over its own multilingual results on the small labeled comparison.
- Reference validation verifies linkage to supplied evidence. Human review remains appropriate for claim accuracy and subjective assessments.
- OCR accuracy depends on the page and the installed language. Extraction and analytics enforce bounds. Spreadsheet formulas are never executed.
- SQLite, in-process workers and caches target a bounded single-host deployment. Full extended-scale vector ingestion, representative concurrent workloads and generalization to an independent retrieval corpus remain open.
- The final Docker check had no running daemon. Workspace disconnect and administrator revocation preserve data. Whole-workspace purge is outside this release.
- Post-release maintenance covers security, provider compatibility, critical bugs, dependencies, reproducibility and documentation. [Maintenance policy](docs/Maintenance-Policy.md)

## Documentation

| Topic | Documents |
| --- | --- |
| Status and decisions | [Current status](docs/CURRENT_STATUS.md) · [Implementation tracker](docs/IMPLEMENTATION_TRACKER.md) · [Release notes](docs/RELEASE_NOTES_V2.0.0.md) · [Engineering history](docs/PROJECT_HISTORY.md) · [Changelog](docs/Changelog.md) |
| Architecture | [System](docs/Architecture.md) · [Agent execution](docs/Agent-Architecture.md) · [Frontend](docs/Frontend-Architecture.md) · [Requirements](docs/SRS.md) |
| Operation | [API reference](docs/API-Reference.md) · [Deployment](docs/deployment.md) · [Demo guide](docs/DEMO_GUIDE.md) |
| Evidence | [Technical case study](docs/Technical-Case-Study.md) · [Benchmarks](docs/Benchmarking.md) · [Research program](docs/Research-Roadmap.md) |
| Maintenance | [Vision](docs/Vision.md) · [Maintenance policy](docs/Maintenance-Policy.md) · [Release checklist](docs/Final-Release-Plan.md) |

Maintained by **Arnav Bhatt**. KIP is available under the [MIT License](LICENSE).
