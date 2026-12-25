# SafeSphere AI

**From harmful online comments to reviewable, source-grounded evidence.**

SafeSphere AI is a Bangladesh-first, AI-assisted social safety and evidence platform for authorized Facebook Pages. It brings multilingual and multimodal comment analysis, incremental incident detection, Bangladesh policy retrieval, private evidence reports, human review and accountable delivery into one database-first workflow.

Built with Next.js, FastAPI and PostgreSQL/Neon, with private Cloudinary or S3-compatible storage. The advanced architecture supports independently deployable workers, versioned findings and model-agnostic inference. A separate local hackathon profile demonstrates a smaller, sequential workflow without removing the advanced implementation.

> **Project status (2026-12-15):** core G1–G6 implementation is in the repository, with operational and external acceptance gates still open. Main application baseline [`cb65f03`](https://github.com/Rafi12234/SafeSphere-AI/commit/cb65f035c0e2b4a87f52193b4b5cbead51a5ac30) passed [backend and frontend CI](https://github.com/Rafi12234/SafeSphere-AI/actions/runs/49606472655). The private-storage integration passed on the final application PR head. Neon is at `0039_gemini_free_trial`. The hosted Vercel/Render hackathon pipeline is not yet activated. See [implementation status](docs/engineering/16_IMPLEMENTATION_PLAN.md).

## Contents

- [Problem and solution](#problem-and-solution)
- [Advanced system architecture](#advanced-system-architecture)
- [End-to-end execution workflow](#end-to-end-execution-workflow)
- [Five AI agents and MCP](#five-ai-agents-and-mcp)
- [Evidence, human review and delivery](#evidence-human-review-and-delivery)
- [Scale, reliability and cost governance](#scale-reliability-and-cost-governance)
- [Goal-by-goal implementation status](#goal-by-goal-implementation-status)
- [Technology stack and repository](#technology-stack-and-repository)
- [Getting started](#getting-started)
- [Verification and deployment](#verification-and-deployment)
- [Engineering documentation](#engineering-documentation)

## Problem and solution

Online harassment may appear in Bengali, English, Banglish, images, GIFs, videos and mixed-media replies. Reading large comment threads manually makes it difficult to identify patterns, understand context, preserve original evidence and prepare a defensible report. A keyword filter alone cannot reliably distinguish abuse from legitimate criticism, quotation, satire or counterspeech.

SafeSphere is designed to assist an authorized Page operator with:

- Persistent retrieval, private storage and a fast saved-comment dashboard.
- Contextual AI assessment with language, category, severity, evidence spans, uncertainty and review requirements.
- Independent image, GIF and video analysis with explicitly reported coverage.
- Incremental incident grouping and immutable evidence snapshots.
- Source-grounded Bangladesh policy references and Bengali-capable PDF reports.
- Human approval, corrections, version history and controlled delivery.
- Transparent budgets, actual usage records and auditable actions.

AI findings are candidates for human review, not determinations of identity, criminal guilt or legal admissibility. The current scope is an authorized team-controlled Page prototype, not unrestricted Facebook collection or public SaaS.

## Advanced system architecture

The system is a modular monolith with separately deployable, bounded workers. PostgreSQL is the authoritative control plane; workers exchange durable database-backed task envelopes rather than depending on browser sessions or a giant in-memory prompt. External broker and GPU infrastructure are optional future scaling choices, not mandatory components of the local demo.

```mermaid
flowchart TB
    U["Next.js dashboard / authorized operator"] <--> API["FastAPI • session • workspace RBAC"]
    FB["Authorized Facebook Pages"] <--> GW["Meta gateway • shared rate budgets"]
    FB --> WH["Verified webhook inbox"]
    API --> R["Run controller • budget • scheduler"]
    WH --> F["Bounded fresh-event hydration"]
    F <--> GW
    R --> Q["Durable historical fetch queue"]
    Q --> ING["Ingestion worker • max 100 records"]
    ING <--> GW
    ING --> DB[("Neon / PostgreSQL<br/>comments • versions • outbox • batches")]
    F --> DB
    API <--> DB
    DB --> D["Transactional outbox dispatcher"]
    D --> A1["A1 text"]
    D --> CAP["Media capture • validate • hash"]
    CAP --> OBJ[("Private Cloudinary / S3")]
    OBJ --> A2["A2 image / GIF / video<br/>frames • OCR / ASR when approved"]
    A1 --> FU["Exact-version stage results / fusion"]
    A2 --> FU
    FU --> DB
    FU --> BAR{"All required members terminal?"}
    BAR -->|Yes and authorized| Q
    BAR -->|Pending| WAIT["Wait for required stages / resolve holds"]
    WAIT --> BAR
    FU --> A3["A3 incremental incident projection"]
    A3 --> E["Evidence cases • immutable snapshots"]
    P[("Reviewed Bangladesh policy corpus<br/>FTS / optional pgvector")] --> A4["A4 report drafting"]
    E --> A4
    A4 --> PDF["Versioned PDF + manifest + hash"]
    PDF --> OBJ
    PDF --> H{"Human review"}
    H -->|Correct| REV["Revision thread / new version"]
    REV --> A4
    H -->|Reject| REJ["Rejected • no sending"]
    H -->|Approve| PKG["Exact-version delivery package<br/>step-up + recipient consent"]
    PKG --> MAN["Audited manual export"]
    PKG --> MAIL["Local personal-email trial only"]
    API <--> MCP["Scoped Social / Safety & Evidence / Policy MCP"]
    MCP <--> A5["A5 Safety Copilot"]
    A5 <--> TG["Telegram feedback / minimal notices"]
    A5 --> REV
```

The diagram describes the logical advanced architecture, including guarded optional components, not an inventory of currently deployed services. In particular, advanced video/audio signals, paid provider execution, policy corpus, messaging and external delivery require separate reviewed configuration.

### Architectural boundaries

| Layer | Responsibility |
|---|---|
| Presentation | Dashboard, posts, stored timeline, real analysis progress, scans, cases, reports, Copilot, billing, settings |
| API and authorization | Revocable sessions, CSRF/origin checks, selected Page and workspace authorization, typed bounded requests |
| Ingestion | Meta gateway, cursor checkpoints, persistent upserts, content versions, shared rate limits and webhook hydration |
| Storage | PostgreSQL for text, metadata, versions, jobs and evidence; authenticated private objects for permitted media and PDFs |
| Execution | Durable leased queues, per-post batches, modality-specific stages, version fencing, fusion and actual usage |
| Intelligence | A1–A5 agents, model registry, routing, policy retrieval and scoped MCP tools |
| Governance | Human review, exact-version packages, audit events, retention, budgets, health and release checks |

See [architecture](docs/engineering/03_ARCHITECTURE.md), [database](docs/engineering/04_DATABASE.md) and the controlling [unified batch workflow](docs/engineering/18_UNIFIED_BATCH_WORKFLOW.md).

## End-to-end execution workflow

### 1. Authorized Page and one-click analysis

The operator signs in, connects an authorized Facebook Page, selects a cached post, reviews retention and execution scope, and starts an analysis run. The advanced launch validates the actor, workspace, connection, post, model approvals and finite budget. It returns a durable job rather than waiting for the whole post in one HTTP request.

### 2. Sequential historical batches with parallel modality workers

Each post can have one open historical page batch, containing up to 100 accessible comments. For a stable post with 5,302 accessible comments, the ideal retrieval is 54 pages (53 × 100 + 2). Actual pages depend on Meta's cursor and returned records.

```mermaid
sequenceDiagram
    actor Owner
    participant API as Run API
    participant DB as PostgreSQL
    participant I as Ingestion
    participant M as Meta gateway
    participant W as A1/A2 modality workers
    participant B as Batch barrier
    Owner->>API: Start Analysis (approved scope and cap)
    API->>DB: Create durable scoped run
    API-->>Owner: Job ID and progress
    loop Until accessible history exhausted
        I->>DB: Claim one historical page
        I->>M: Fetch up to 100 using provider cursor
        M-->>I: Comments and next cursor
        I->>DB: Persist versions, batch members and outbox atomically
        par Text tasks
            W->>DB: Claim text, save validated findings
        and Image tasks
            W->>DB: Claim image, save validated findings
        and GIF tasks
            W->>DB: Claim GIF, save validated findings
        and Video tasks
            W->>DB: Claim video, save findings and coverage
        end
        W->>DB: Store applicable fusion and terminal outcomes
        B->>DB: Check all required member/stage outcomes
        B->>DB: Close batch and release exactly one next page
    end
    API-->>Owner: Final coverage and current results
```

- A database transaction persists comments, content hashes/versions, cursor checkpoint, immutable batch membership and task outbox.
- A1 text and A2 image/GIF/video workers process only applicable stages. Mixed content can require multiple stages and fusion. A 100-comment ingestion page is **not** one 100-comment model prompt.
- Compatible unchanged results can be reused; edits or relevant context/model/policy changes invalidate the appropriate results.
- Every member reaches a terminal outcome: analyzed, reused, superseded, partial/unavailable or failed. A pending/retrying task prevents historical advancement. A failed/unavailable stage is never counted as benign or successfully analyzed.
- The next cursor is released only after the terminal barrier and authorization/budget checks. Multiple posts may progress independently under bounded fair scheduling.

### 3. Fresh comments, edits and removal events

Advanced monitoring uses a separate, bounded fresh-event lane: signed webhook receipt, deduplication, current-state hydration and reconciliation through the shared gateway. A new or edited comment can be analyzed without refetching the historical post. An older result cannot overwrite the current version. No deletion is inferred merely from an absent comment. Live subscriptions and permission/ordering behavior require external verification.

### 4. Private storage and media preparation

Text and identity metadata available through the authorized source stay in PostgreSQL. Media capture validates the source, type, size and bytes, records SHA-256 and retains private objects by scope and generation. Saved media playback uses authenticated, scoped endpoints; expiring source URLs are not permanent evidence.

Image analysis uses prepared visual inputs; GIFs use bounded timed frames; video uses sampled frames with optional separately reviewed OCR and speech transcription in the advanced environment. Sampled video cannot claim full coverage. Original permitted bytes and derivatives are distinct from model observations. Unsupported, expired or missing media is surfaced explicitly.

## Five AI agents and MCP

| Agent | Purpose | Outputs and execution |
|---|---|---|
| **A1 — Text Safety** | Analyze Bengali, English, Banglish and mixed-script language, intent and context | Independent structured text findings, label, severity, exact evidence spans, explanation, uncertainty, coverage and review flag |
| **A2 — Multimodal Safety** | Analyze image, GIF and video content, optional reviewed OCR/audio transcription | Modality findings, frame observations, machine-read text, partial coverage and mixed-content fusion |
| **A3 — Incident Intelligence** | Project current findings into scoped incident groups | Incremental grouping, severity, review state and evidence references; no unsupported identity inference |
| **A4 — Evidence & Report Writer** | Prepare evidence-grounded, versioned reports | Immutable manifests, private Bengali-capable PDF, verified policy passages, hashes and limitations; deterministic local mode or approved paid report adapter |
| **A5 — Safety Copilot** | Assist authorized operators with scoped questions and report revision proposals | Bounded tool-grounded answers, reference selection and review focus; human-confirmed revisions, never autonomous approval or sending |

A1/A2 provider adapters use model revision, prompt, policy and extractor keys, validated structured outputs and real usage receipts. The advanced path includes approved OpenAI online, text microbatch/asynchronous Batch and escalation components, optional reviewed loopback inference and Gemini integrations. Model selection is an activation/evaluation decision, not an assumption that every candidate model works.

The three MCP servers are typed **logical in-process tool interfaces**, not three separately deployed public network servers:

| MCP server | Scope |
|---|---|
| Social MCP | Stored Page/post/comment and run information; authorized analysis requests through existing gates |
| Safety & Evidence MCP | Findings, incidents, cases and exact report versions; controlled draft actions |
| Policy MCP | Approved source search, exact source/version retrieval and citation verification |

The A5 Copilot can propose changes and obtain limited source references. Telegram pairing, feedback and minimal notifications are implemented behind configuration and verification gates; final approval stays in the authenticated web UI. WhatsApp is deferred by owner decision. See [AI execution](docs/engineering/07_AI_EXECUTION.md) and [MCP/Copilot](docs/engineering/11_MCP_COPILOT_MESSAGING.md).

## Evidence, human review and delivery

A3 groups current findings using workspace/Page scope, supported author identity (or an isolated unknown-author group), category and time window. Reviewers select relevant evidence; original captured comment text, source version, available scoped author metadata, source link, timestamps and retained-media hashes are preserved with provenance. AI interpretation is separate from original evidence.

The Bangladesh policy pipeline supports official source/version registration, explicit approval and applicability dates, exact-span chunks, PostgreSQL full-text search, optional pgvector hybrid retrieval, and citation verification. Unapproved, stale or unsupported sources require abstention. A legal reviewer must validate substantive relevance. Code availability does not imply a complete approved legal corpus.

A4 produces a private PDF with a versioned manifest, integrity hash, evidence, AI assessment, coverage, policy citations where available, and limitations. Review actions are:

| Action | Effect |
|---|---|
| Approve | Records review of the exact report version; does not by itself authorize sending |
| Correct | Creates a revision proposal and then a new immutable report version after confirmation |
| Reject | Records rejection; prevents treating that version as approved |

The approved delivery package binds the latest reviewed report, exact PDF bytes/hash, recipient and explicit consent to a step-up authenticated session. Advanced delivery defaults to manual export. The local hackathon route can send the verified PDF to one configured personal Gmail trial recipient after separate confirmation; an uncertain dispatch is held rather than retried blindly. SMTP acceptance is not proof of inbox delivery or an official submission to an authority.

The local automatic draft worker creates **incident-group** PDFs (up to ten retained evidence items per draft) after an opted-in run completes and incident projection drains. It does not produce one consolidated PDF of every comment or create a complaint when no incident candidate exists. Original media are referenced by integrity metadata, not embedded as raw video/audio in the PDF.

## Scale, reliability and cost governance

Designed for 100K–1M accessible comments per post, with a separate 10M aggregate evaluation target. These are design/test targets, not production capacity guarantees.

- Indexed, bounded stored-comment queries, cursor pagination and transactional statistics avoid full-post browser payloads and repeated Meta retrieval.
- Per-post barriers, durable leases, idempotent task keys, bounded retries, terminal outcomes and version fences support restart and replay.
- Model execution outside long transactions, shared provider pacing, exact usage receipts and ambiguous-dispatch holds protect cost and integrity.
- Atomic workspace/run budget reservation precedes paid calls. Actual units and immutable price versions determine cost; reused results do not create new model charges.
- Commercial ledger implements a 30% markup on eligible distinct provider costs, not a 30% profit margin. Review statements and adjustments are not final tax invoices or a payment gateway.
- Scope validation, private object access, retention controls, security throttling, redacted operational metrics, audit events and backup/restore checks are layered safeguards.

See [scale and acceptance](docs/engineering/15_SCALE_AND_ACCEPTANCE.md), [billing](docs/engineering/13_COSTS_AND_BILLING.md) and [security](docs/engineering/14_SECURITY_AND_OPERATIONS.md).

## Goal-by-goal implementation status

Status describes the current application code and test evidence; it does not mean every external service or production acceptance gate has been exercised.

| Goal | Implemented scope | Remaining acceptance / deferred work |
|---|---|---|
| G1 — Persistent database-first core | Authentication/workspace, authorized Page retrieval, durable ingestion, versioning, saved timeline, lifecycle controls | Hosted worker, permission, retention and production recovery validation |
| G2 — Incremental sync and media | Shared gateway, reconciliation, signed webhook inbox, private storage adapters, outbox, modality queues, batch barrier, progress | Live webhook subscriptions, real Cloudinary capture/playback and deletion/recovery validation |
| G3 — A1/A2/A3 | Real provider adapters, structured contracts, metering, bounded routing, fusion, launch/controls and incident projection | Live model access, scoped transfer/quality approvals, evaluated multilingual/multimodal accuracy and real throughput |
| G4 — Evidence, RAG, A4 | Scoped snapshots, source register, FTS/optional vector retrieval, citations, PDF and exact-version review | Approved corpus, substantive legal review and live private report/storage validation |
| G5 — MCP, A5, messaging and delivery | Three typed logical MCP interfaces, Copilot, revision workflow, Telegram and audited manual export; separate local trial email | Live bot and mail verification; official delivery not implemented; WhatsApp deferred |
| G6 — Commercial and release | Actual/held ledger, cap/review UI, health sampling, auth throttling, backup/restore tests, aggregate harness, release evidence checks | Full scale acceptance, production SLO/restore/privacy/security signoff, tax/payment and public Meta approval |

The detailed [living implementation plan](docs/engineering/16_IMPLEMENTATION_PLAN.md) retains the SS task IDs and individual exit criteria.

## Technology stack and repository

| Layer | Technology |
|---|---|
| Frontend | Next.js, React, TypeScript; server-side API rewrite |
| Backend | Python, FastAPI, SQLAlchemy, Pydantic, Uvicorn |
| Database | PostgreSQL / Neon; reviewed SQL and Alembic; optional pgvector |
| Private objects | Authenticated Cloudinary or S3-compatible storage |
| Model transport | Approved OpenAI/Gemini adapters and optional local inference |
| Media / PDF | Pillow, FFmpeg, reviewed Tesseract/ASR integrations, WeasyPrint, Noto Sans Bengali |
| Messaging | Telegram Bot API; local Gmail SMTP trial |
| Delivery / CI | Vercel frontend, Render API, GitHub Actions, pytest, disposable PostgreSQL |

```text
SafeSphere-AI/
├── backend/
│   ├── app/                     # API, agents, durable workers and governance
│   ├── alembic/versions/         # Reviewed migration SQL and version wrappers
│   ├── benchmarks/               # Scale, evaluation and diagnostic harnesses
│   ├── tests/                    # Backend tests and disposable integrations
│   ├── .env.example              # Local hackathon profile
│   └── .env.advanced.example     # Advanced server configuration
├── frontend/                    # Next.js application and frontend tests
├── database/                    # Authoritative baseline SQL
├── docs/engineering/            # Architecture, task tracker, activation guides
├── docs/                        # Public privacy, terms and deletion pages
└── .github/workflows/            # CI, private storage and scale workflows
```

## Getting started

Choose the local hackathon or advanced profile. Do not copy a local-only configuration to production.

### Local hackathon with reviewed text

For a real Facebook Page comment, Gemini free-tier classification, incident review and a private downloadable PDF, follow the [text-only quickstart](docs/engineering/HACKATHON_QUICKSTART.md#text-only-facebook-trial-with-unpaid-gemini). This opt-in Linux/WSL profile uses only owner-selected text versions. It requires permission for unpaid processing and needs no Cloudinary, S3, SMTP or media decoder. A safe comment produces no complaint.

### Local hackathon with media

Use a supported Linux environment with Python 3.12, Node.js 22, PostgreSQL/Neon connectivity, FFmpeg and the PDF/font dependencies documented in the [quick start](docs/engineering/HACKATHON_QUICKSTART.md). Review decoder isolation before enabling media analysis.

Copy `backend/.env.example` to `backend/.env`. Preserve existing database URL, JWT secret, Facebook application credentials and token encryption key. Fill the Cloudinary keys and Gemini credential locally. Example **placeholders only**:

```dotenv
SAFESPHERE_PROFILE=hackathon
DATABASE_URL=
JWT_SECRET=
FACEBOOK_APP_ID=
FACEBOOK_APP_SECRET=
FACEBOOK_CONFIG_ID=
FACEBOOK_TOKEN_ENCRYPTION_KEY=
CLOUDINARY_CLOUD_NAME=
CLOUDINARY_API_KEY=
CLOUDINARY_API_SECRET=
AI_REAL_PROVIDER=gemini_free
GEMINI_FREE_REAL_CONTENT_ENABLED=true
GEMINI_API_KEY=
AI_A2_DECODER_ISOLATION_APPROVED=false
SMTP_EMAIL=
SMTP_APP_PASSWORD=
CYBERCRIME_EMAIL=
```

The decoder flag must only be set true after verifying the required isolation. Free Gemini real-run mode is restricted to controlled, authorized, owner-reviewed, nonpersonal, nonconfidential, nonsensitive stored content; stripping author metadata is not anonymization. It snapshots exact stored versions and retained media, uses one key and one sequential request at a time with conservative application caps, and stops on ambiguous submissions or quota rejection. No cross-project quota hopping. Verify the available model and its exact returned revision; review the [provider terms](https://ai.google.dev/gemini-api/terms). The separate fixed synthetic sample mode is not a real finding. Paid real-content inference has its own reviewed approvals and billed credential.

```bash
cd backend
python -m pip install -r requirements.txt
python -m app.hackathon --check
python -m app.hackathon
```

In a separate terminal:

```bash
cd frontend
npm ci
npm run dev -- --hostname 127.0.0.1
```

Open http://localhost:3000. Connect/select an authorized Page, approve retention, prepare and retain comments/media, review the permitted input set and start analysis. Review incident drafts in Cases/Reports. If Gmail is configured, send only after confirming the exact approved package and personal test recipient. Never commit secrets or real evidence.

### Advanced profile

Use `backend/.env.advanced.example` and the subsystem activation guides. Configure the approved provider, exact model registry/price entries, transfer permissions, run/workspace caps, private object storage and reviewed decoder deployment. Enable only the workers and features that have passed their gates.

The API starts with `python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --no-access-log` in a controlled environment. Ingestion, media, outbox, real scheduling, incident projection, A4, messaging and operational workers have independent entry points under `backend/app`; consult activation guides before launching them. Running only the API does not execute queued analyses.

### Database setup

For a fresh disposable database, import the authoritative baseline once, stamp the matching baseline revision, then apply reviewed Alembic upgrades. For an existing populated database, never reimport the baseline or use ORM `create_all` to recreate it. Follow the [reviewed database migration procedure](docs/engineering/04_DATABASE.md), preserve data, and record the actual schema revision. The currently connected Neon schema is already at `0039_gemini_free_trial`; read-only preflight:

```bash
cd backend
python -m app.database_preflight
```

## Verification and deployment

### Verified evidence for this snapshot

| Evidence | Observed result |
|---|---|
| [PR #88](https://github.com/Rafi12234/SafeSphere-AI/pull/88) | Merged into main; subsequent CI passed |
| [Main application CI](https://github.com/Rafi12234/SafeSphere-AI/actions/runs/49606472655) | Backend unit/disposable PostgreSQL integration, restore drill, frontend tests and build passed |
| [Private storage integration](https://github.com/Rafi12234/SafeSphere-AI/actions/runs/49604101617) | Passed on final application PR head; isolated integration is not live Cloudinary verification |
| [Scale benchmark](https://github.com/Rafi12234/SafeSphere-AI/actions/runs/49604101564) | Retained; latest retry missed 500K enqueue p95 (639.146 ms vs 500 ms target). Owner waived scale acceptance for hackathon merge only |
| Neon schema | Read-only check confirmed 0039, 103 tables and zero unvalidated constraints; prior migration verified preserved counts and no checked scope mismatches |

Provider inference/evaluation, actual retained-media processing, PDF and email through the complete live workflow remain to be verified together. Synthetic CI/mock transports do not prove external credentials, inbox delivery or legal quality. Full 10M aggregate acceptance remains open.

### Hosted deployment

The existing frontend is deployed through Vercel and the API service through Render. Frontend configuration uses `BACKEND_INTERNAL_URL` pointing at the approved backend HTTPS URL. Keep database, Facebook, Cloudinary, model and mail secrets server-side on Render. Do not expose them through public frontend environment variables.

**Current limitation:** the hackathon profile enforces localhost origin/callback and insecure local cookies; it is not compatible with the existing hosted service merely by adding credentials. The current Render API start command does not start the analysis/report workers, the Linux decoder/PDF system dependencies need deployment configuration, and Gmail SMTP is not usable on Render Free's blocked SMTP ports. Hosted hackathon support requires a reviewed hosted profile, supervised workers and compatible email transport (e.g. authorized HTTPS email API), followed by a live smoke test. Do not weaken cookie, origin, authorization or decoder controls to force deployment.

## Engineering documentation

Start with the [engineering handbook](docs/engineering/README.md). Architecture documents describe the full design and may preserve historical implementation notes; the current-state page and tracker distinguish newer evidence from older snapshots.

| Topic | Reference |
|---|---|
| Product and scope | [01 Product](docs/engineering/01_PRODUCT.md) |
| Implementation evidence | [02 Current state](docs/engineering/02_CURRENT_STATE.md) · [16 Implementation plan](docs/engineering/16_IMPLEMENTATION_PLAN.md) |
| Architecture and data | [03 Architecture](docs/engineering/03_ARCHITECTURE.md) · [04 Database](docs/engineering/04_DATABASE.md) · [18 Unified batch workflow](docs/engineering/18_UNIFIED_BATCH_WORKFLOW.md) |
| Ingestion and storage | [05 Sync/Meta](docs/engineering/05_SYNC_AND_META.md) · [06 Media](docs/engineering/06_MEDIA_AND_STORAGE.md) · [Cloudinary activation](docs/engineering/CLOUDINARY_ACTIVATION.md) |
| Agents and reports | [07 AI execution](docs/engineering/07_AI_EXECUTION.md) · [08 Incidents](docs/engineering/08_INCIDENTS_AND_CASES.md) · [09 Policy RAG](docs/engineering/09_POLICY_RAG.md) · [10 Reports](docs/engineering/10_EVIDENCE_AND_REPORTS.md) · [11 MCP](docs/engineering/11_MCP_COPILOT_MESSAGING.md) |
| Operations and acceptance | [12 API/UX](docs/engineering/12_API_AND_UX.md) · [13 Costs](docs/engineering/13_COSTS_AND_BILLING.md) · [14 Security](docs/engineering/14_SECURITY_AND_OPERATIONS.md) · [15 Scale](docs/engineering/15_SCALE_AND_ACCEPTANCE.md) · [17 Decisions](docs/engineering/17_WORKFLOW_AND_DECISIONS.md) |
| Activation | [Hackathon](docs/engineering/HACKATHON_QUICKSTART.md) · [G3](docs/engineering/G3_ACTIVATION.md) · [G4](docs/engineering/G4_ACTIVATION.md) · [G5](docs/engineering/G5_ACTIVATION.md) · [G6](docs/engineering/G6_ACTIVATION.md) |

## Public legal information

[Privacy policy](docs/privacy-policy.md) · [Terms](docs/terms-of-service.md) · [Data deletion](docs/data-deletion.md) · [Legal & support](docs/index.md).

Keep the published legal URLs stable for Meta. External permission and public release remain separate from authorized prototype use. Engineering documentation is excluded from the generated legal site, not private within the repository.
