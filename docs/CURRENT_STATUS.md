# KIP v2.0.0 current status

KIP targets **v2.0.0** on `release/kip-v2.0`. The React application is the primary interface. FastAPI coordinates scoped retrieval, conversation and agent execution, persistent ingestion, data analytics and workspace access. The [release notes](RELEASE_NOTES_V2.0.0.md) and [tracker](IMPLEMENTATION_TRACKER.md) record the release state and outstanding verification.

| Subsystem | Current behavior |
| --- | --- |
| Knowledge Chat | Retains conversations, resolves follow-ups and current inventory, and exposes evidence and execution coverage. |
| Agent Studio | Runs bounded, profile-driven workflows over authorized sources with citations, execution traces and export. |
| Document Library | Tracks uploads and job progress, sources, versions, derived indexes and confirmed deletion. |
| Data Intelligence | Computes typed statistics and charts from authorized retained files, including eligible datasets waiting for embeddings. |
| Workspaces | Supports administrator or eligible local provision, session reconnect, recovery exports, label updates and disconnect. |
| Deployment | One backend process with persistent local state is the durable reference. React and FastAPI can share an origin in a production build. |

## Release verification

Public demo acceptance is a release gate for the hosted portfolio experience. The local demo regression passed 555 backend tests and seven production-build Chrome scenarios using synthetic files and deterministic providers. After configuring Render, verify anonymous launch, browser restoration, sample evidence and analytics, a small upload, and quota messaging from the public origin before marking the hosted demo verified. [Render demo configuration](deployment.md#public-demo-on-render-free)

Release stabilization verified 552 backend tests, Ruff, all seven historical benchmark artifacts, frontend typecheck, lint and production build, and six production Chrome scenarios after targeted retries. The isolated Windows launcher reported the configured extended profile through the frontend proxy. A separate live Gemini probe evaluated six synthetic documents, returned two starred lines and supplied two citations. Docker validation was unavailable on the test machine. [Release closure and evidence](IMPLEMENTATION_TRACKER.md#release-closure)

| Checkpoint | Backend pytest | Where to find the record |
| --- | ---: | --- |
| v1.3 performance engineering | 397 | [Historical evaluation harness status](../evaluation/README.md#historical-status-v130) |
| v1.4 engineering baseline, `cdf3067` | 457 | [Baseline handover](BATCH_A_HANDOVER.md) |
| v2.0 product and persistence acceptance | 483 | [First consolidated acceptance](IMPLEMENTATION_TRACKER.md#p6--acceptance-checkpoint) |
| v2.0 intelligence and scalability acceptance | 529 | [Intelligence milestone](IMPLEMENTATION_TRACKER.md#intelligence-and-scalability-milestone) |
| v2.0 final stabilization | **552** | [Release closure](IMPLEMENTATION_TRACKER.md#release-closure) |

These are counts from successive test suites. The final documentation audit verified the release references and configuration template. Application acceptance remains the recorded 552-test run. GitHub publication is a separate maintainer step.

## Known limits

- Whole-workspace purge is unavailable. Browser disconnect and administrator revocation remove access through their respective mechanisms. [Deletion and retention behavior](Architecture.md#workspace-lifecycle-and-deletion)
- The release test configuration is single-host. Full extended-profile vector ingestion and 250 MiB / 10 GiB limit tests remain unverified.
- Citation references, evidence availability and task coverage have practical checks. Universal semantic verification remains open.
- Local English BGE inference is optional. Independent-corpus generalization and a comprehensive multilingual retrieval evaluation remain open.
- Optional OCR is bounded by local tooling, language files and extraction quality.
- Render's free filesystem loses local workspace data on replacement. Hosted provider quotas and failures can pause ingestion or prevent generation.
- Container build and startup need a working Docker daemon and are tracked separately.

See [deployment](deployment.md), [engineering evaluation](Benchmarking.md), and [maintenance policy](Maintenance-Policy.md).
