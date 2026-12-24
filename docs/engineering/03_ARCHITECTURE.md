# 03 — Target architecture and component boundaries

**Decision:** modular monolith with separately deployable workers, PostgreSQL source of truth, private S3-compatible object storage, durable queue/outbox, shared rate governance. Keep existing Next.js/FastAPI. No synchronous full-post ingest or full-post model prompt.

```mermaid
flowchart TD
    Meta[Authorized Meta Pages] --> Gateway[Social provider gateway and rate limiter]
    Meta --> Inbox[Verified webhook inbox]
    Inbox --> Scheduler[Scheduler and reconciliation]
    API[FastAPI application API] --> Scheduler
    Scheduler --> Jobs[Durable ingestion queue]
    Jobs --> Ingest[Ingestion workers]
    Ingest <--> Gateway
    Ingest --> DB[(PostgreSQL: comments, state, outbox)]
    DB --> Dispatch[Outbox dispatcher]
    Dispatch --> Text[A1 text workers]
    Dispatch --> Media[Media download and processing workers]
    Media --> Store[(Private object storage)]
    Media --> Visual[A2 visual workers]
    Text --> Findings[(Versioned findings)]
    Visual --> Findings
    Findings --> Incident[A3 incremental incident processing]
    Incident --> Cases[Review and evidence cases]
    Policy[Verified Bangladesh Policy RAG] --> Report[A4 report drafting]
    Cases --> Report
    Report --> Store
    API <--> DB
    API <--> Findings
    API --> Store
    UI[Next.js dashboard] <--> API
    Copilot[A5 copilot via scoped MCP] <--> API
    Copilot <--> Chat[Telegram and WhatsApp]
    Report --> Approval[Human exact-version approval]
    Approval --> Delivery[Manual export or supported delivery]
```

Logical boxes may share the same physical PostgreSQL or worker binary; diagrams are target design, not deployed services.

## Critical data flows and invariants

The [unified batch workflow](18_UNIFIED_BATCH_WORKFLOW.md) is the controlling contract. Historical fetch is sequential per post; workers within a page are concurrent; a durable barrier releases the next historical fetch only after every member has a terminal outcome. Fresh verified changes use a separately bounded lane. The diagram shows components, not permission to fetch ahead.

- **Read path:** browser -> authenticated API -> indexed DB page/aggregate -> optional authorized object URL. No Meta requests during normal revisits. Never buffer all comments or videos in web process. Live viewer becomes bounded diagnostic route, not main UX.
- **Write path:** one Start Analysis action returns 202 + durable per-post run IDs (target). Validate tenant, selected connection/post and budget; idempotent enqueue. Ingestion worker makes one cursor request, normalizes, bulk upserts, writes checkpoints, batch membership and outbox in same transaction (membership/barrier pending SS-050). Do not send model requests in that transaction.
- **Change path:** webhook receiver verifies raw signature, persists inbox event, ACKs quickly; workers hydrate only missing fields and reconcile out-of-order events. Retry bounded; ambiguous deletion is not proof.
- **Processing path:** independent media/A1/A2 queues; context-aware fusion creates versioned finding; A3 incremental aggregation; A4 only on selected case; A5 bounded retrieval. The next historical page waits for the current batch barrier; fresh events may queue and hydrate through a bounded lane while analysis runs. Online/urgent work does not wait behind historical backfill. Per-version current-result fencing prevents stale edits from overwriting newer results.
- **Delivery path:** report draft, review, immutable approved package, explicit authenticated approval, authorized delivery or manual export. No agent or generic MCP tool can authorize external sending.

## Interfaces (proposed, not yet implemented)

| Interface | Contract / adapter |
|---|---|
| SocialProvider | fetch_posts, fetch_comment_page, hydrate_comment, verify_event; FacebookAdapter; typed sanitized errors and usage headers |
| CommentRepository / UnitOfWork | scoped upsert and read, checkpoint + outbox atomic commit; SQLAlchemy/PostgreSQL |
| JobQueue | enqueue, claim, ack, retry, lease/heartbeat, dedup key, dead letter; Postgres adapter first; at-least-once |
| ObjectStorage | put stream with checksum, head, range get, delete, short signed read; S3 compatible adapter; no filesystem assumption |
| ModelProvider | capabilities, classify structured, embed, transcribe, submit/poll batch; version registry and metered result |
| MessagingAdapter | verify event, normalize inbound, send approved template/notice, reconcile receipt |
| PolicyRetriever | approved version/date/language search and citation lookup |

Use Python modules/domain services, typed schemas, explicit dependency injection; no separate service per interface initially. HTTP boundaries only where meaningful (MCP, public API, managed providers). Workers use service-specific credentials, common repository contracts and scoped job data, not browser cookies.

## Durable work design

Job payload carries IDs, versions, priority, trace ID; not tokens, raw media or arbitrary URLs. State pending/running/retry/completed/failed/cancelled; terminal failure replay explicitly audited. Lease ownership fencing; atomic completion before acknowledging; recovery of expired leases; bounded backoff/jitter. Queue at-least-once, effects idempotent. Separate pools for Meta, media download, CPU extraction, A1, A2, incident, report, messaging/maintenance. Prioritize fresh/urgent over backfill and tenant fair-share.

Outbox: insert event and source changes together; dispatcher claims rows, delivers, marks processed after acknowledgment. Duplicates expected; unique per-task effect keys. If same DB queue, enqueue downstream work transactionally. When migrating to external broker keep outbox and consumer idempotency. Never rely on a bare in-memory task or HTTP background callback for durable work.

## Deployment evolution

| Layer | Prototype | Production options |
|---|---|---|
| Frontend | Next.js on local/Vercel | CDN + stateless replicas |
| API | FastAPI / Render | containers on managed compute |
| PostgreSQL | Neon | Neon or RDS/Aurora PG/Cloud SQL |
| Object storage | local MinIO or S3-compatible | private S3/R2 or compatible |
| Queue | PostgreSQL SKIP LOCKED | Postgres or managed queue (e.g. SQS) |
| Coordination | Postgres transactional budget first | Redis-compatible distributed limiter/cache |
| Search | indexed PostgreSQL, FTS | add dedicated search only when measured |
| RAG | pgvector + FTS when supported | same or vector adapter |
| Media | FFmpeg/Pillow sandbox | isolated CPU/GPU pools |
| Observability | structured redacted logs | OpenTelemetry + metrics/traces/alerts |

Changing DATABASE_URL alone does not move historical data. Use tested schema/data migration, encrypted secrets, restore checks, pool limits, cutover, rollback. Keep portable PG SQL and capabilities checks; object storage portability includes copying objects/checksums and endpoint credentials. No provider-specific database logic in agent orchestration. Benchmark before partitions/shards/replicas/Kafka/Kubernetes.

## Implemented D13 foundation boundary
D13 rebase, 0010: existing ingestion jobs explicitly execution_kind=preparation (including all existing history/window records). The legacy retrieval path remains only for truthful transitional preparation and diagnostics, not real analysis. Analysis-controlled historical jobs use the same provider/persistence transaction but open a scoped immutable page batch and exact-version membership, create required modality/fusion stage records, and transition to awaiting_analysis. The normal worker claims preparation only; no public analysis enqueue, no production analysis activation, and no model inference. Internal barrier release requires terminal member and stage outcomes, is serialized on job lock and fails closed on authorization loss; repeated release cannot enqueue duplicate pages. Terminal partial/failed outcomes do not count as successful analysis. Scope/FKs/unique open batch and active-post index prevent conflicting preparation; disconnect cancels open batch and purge refuses dependent analysis batches. Future SS-050 still needs actual stage leases/results, context keys/reuse, current-version/stale result and supersession fencing, pause/budget gates, fresh event lane, crash/load tests and real stage dispatcher integration. Synthetic tests use manually injected terminal states, not actual AI.

### SS-046 implemented queue boundary
SS-046 0013: scoped processing_tasks with exact-version and outbox/batch-stage FKs, unique deterministic envelope keys, transactional metadata-only outbox dispatch+ACK, explicit text/image/GIF/video/fusion pools, SKIP LOCKED claim, lease renewal and owner fencing, bounded retry/dead-letter and stale-version cancellation. Analysis stage envelopes are created atomically with batch membership; preparation events only create route envelopes. Fusion cannot claim until other stages are terminal. No public task mutation endpoint or model calls; stage success requires trusted transactional writer and terminal stage, member outcome/barrier remains SS-050. Optional separate dispatcher is off by default; consumer orchestration, fairness, operator dead-letter replay and production activation pending. Synthetic tests do not represent inference.
