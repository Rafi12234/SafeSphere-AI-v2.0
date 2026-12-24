# 15 — Capacity engineering, tests and release acceptance

Design target 500K–1M accessible comments per post, 10M synthetic aggregate initial workload, multiple tenants. This is not a measured SLA or provider promise. One viral post must not block other tenants/auth/dashboard. Initial fetch hours possible; normal visits DB-only. API page size 100 -> 1M at least 10K requests; bounded page transactions, fair scheduling, no parallelization of dependent cursors. One historical page per post waits for its terminal modality barrier; text/image/GIF/video stage work parallel inside page, fresh-event lane separately bounded. Measure slowest stage and per-batch wall time, not just aggregate model throughput. Local simulated Graph for load, never consume real Meta quota for benchmarks.

## Test pyramid

- Unit: provider normalization text/image/GIF/video/mixed/unavailable, URL validation, cursor/lease/rate math, revision fingerprints, outbox idempotency, batch schema validation, evidence hash, Decimal ledger.
- Disposable PG integration: baseline + all reviewed migrations, unique/FK/tenant constraints, transaction rollback, duplicate webhook/upsert, stale event ordering, crash mid-page and expired lease, queue retry/poison, orphan objects/cleanup, deletion cascade and retained evidence policy. Use mock CDN and object adapter, verify range and authorization; no production data.
- API/frontend: auth/CSRF/RBAC/IDOR, invalid cursor/page size, job enqueue idempotency, generated contract, stale status, signed asset isolation, live vs saved, keyboard/mobile, real vs demo, partial errors. E2E controlled Page smoke for actual fields/media and saved ingestion; don't submit real complaints in test.
- Orchestration: deterministic 5,302-comment fixture (54 ideal pages), no next fetch before all members terminal, duplicate-only/empty page, mixed modalities, stale-version result fence, fresh arrival/edit during active historical batch, retry/partial/crash, budget/revoke/pause, resume idempotency and fair multiple posts. Simulated stages never shown as real AI.
- AI: frozen labeled corpus, per-language/label metrics and calibration, image/GIF/video/audio coverage, batch size comparison, injection, missing IDs/results, timeout/budget/replay. See AI doc. Human reviewers set promotion thresholds, not guessed accuracy.
- RAG/report: effective date, exact source sections, citations, no unsupported claims, Bengali PDF render, manifest checksums, new version invalidates approval, forged/replayed/revoked approval and ambiguous delivery; manual export dry run.
- Ops: backup/restore and connection migration drill, provider outage, 429/cooldown, webhook duplicate/out-of-order, worker crash, object storage failure, cost cap, cancellation, deletion and cross-tenant negative tests.

## Load plan

Generate deterministic synthetic datasets of 10K, 100K, 500K, 1M per post, plus 10M across tenants; label synthetic and isolate in test DB. Include long text/multilingual, null IDs, repeated author IDs, edits, duplicate media metadata, realistic timestamps and varying attachment mix. Mock Meta with cursor latency, partial pages, errors, limits, expired cursors; mock model latency/token usage and media streams; separate bounded sample real provider tests to measure actual throughput/cost. Use k6 or Locust, EXPLAIN ANALYZE/BUFFERS, metrics and CPU/RAM/disk/pool. Define concurrency ramp (e.g. 10/50/100 dashboard clients; 1/4/8 ingestion workers under mock shared budget), record machine/spec/settings and seeded data. Compare cold/warm cache, p95/p99 and resource headroom; no full table counts per click. Tune before increasing workers.

| Proposed acceptance target, not proven | Measurement |
|---|---|
| first stored page p95 <500ms | under documented concurrent workload, 50 items |
| enqueue p95 <500ms, summary p95 <1s | DB only, no Meta in request |
| 1M stored post | bounded browser memory/network, page queries use index |
| repeat fetch/webhook/job | zero duplicate provider comment rows/business effects |
| crash/retry | checkpoint resume, no lost committed outbox |
| tenant isolation | zero cross-tenant reads/writes/assets/tool data |
| provider throttling | shared budgets respected, bounded backoff, fair scheduling |
| analysis | independent result per eligible version, partial visible, no redundant charge on reuse; historical barrier proven, stale result cannot overwrite current |
| normal UX | one Start Analysis, simple progress/results, pause/resume/stop, no routine sync controls; reload durable |
| media | bounded memory/disk/time, valid hash/authorized playback, cleanup |
| retention | delete data/assets as policy, report exceptions |
| disaster recovery | measured RPO/RTO agreed after restore drill |

Scale triggers: queue lag -> scale relevant pool within budgets; DB pool/CPU/IO/query plan -> tune index/batch/connection pool; high read load -> replicas/cache with freshness; queue bloat -> cleanup/archive or external broker; partition/shard only after observed limits and key/FK plan; OpenSearch only if PG search insufficient. Do not claim a provider/region SLA without evidence.

## Release gates

Private hackathon: real authorized Page, initial+delta saved comments and all accessible modalities, real A1/A2 with coverage/eval, A3 human review, source-grounded A4 PDF, A5 and approved messaging subset, exact-version approval/manual export, actual usage ledger, privacy/retention, security/backup and tests. Any external unavailable transport clearly labeled and demo fallback not portrayed real. Public SaaS additionally requires Meta approvals/unrelated eligible Page test, legal/data-sharing retention review, documented SLO/load test and operations, billing and payment compliance, provider messaging approval. No automatically sent complaint without channel and exact approval.

Report template: date, commit, environment/spec, dataset/seed, test commands/results, metrics, costs, limits, defects, reviewers, go/no-go, rollout/rollback. Keep test artifacts without credentials/PII.

SS-047 synthetic DB/queue baseline may use mocked stages after SS-050/051. SS-038/049 must include full real-adapter integration and measured sequential-barrier throughput with representative slow GIF/video stages. Do not silently prefetch historical batches to improve benchmark; any future overlap requires a separate owner-approved decision. See [batch contract](18_UNIFIED_BATCH_WORKFLOW.md).

SS-011: fault-injected page rollback after comment/version/media/outbox/statistics persistence, concurrent SKIP LOCKED claims and shared gateway budget, expired lease fenced even before reclaim, credential-rotation fence, pause during fetch leaves cursor unchanged. 0016 updates statistics freshness on same-type edits. Existing CI covers tenant access, CSRF, signed inbox replay, storage mocks, cursor expiry, dead-letter and sequential/fresh batch barriers. Live transport, real bucket cleanup, restore drill, hostile-load and real AI/evidence end-to-end remain operational/G3+ gates, not claimed tested.

SS-047 benchmark harness: guarded isolated local PostgreSQL 16 CI database, 100K/500K/1M cumulative synthetic comment/version/outbox fixtures, small mixed type distribution and null dates, actual auth/API first/filtered/deep keyset reads, progress and idempotent enqueue at 10 concurrency, query plans, and one actual 100-record synthetic stage/barrier run per size. Captures environment, p50/p95/p99, storage and stage wall time. No real Meta, storage or AI calls. Baseline results must be verified from scale CI artifact/logs before recording measured status; full 10M aggregate, media/AI and production network workloads remain SS-038/049.


SS-049 offline adapter/decoder throughput harness: generated PNG/GIF/MP4, actual bounded A1/A2 request/response validation and mock HTTP usage, independent bounded pools and a simulated sequential page barrier, per-pool wall and p95, throughput and 1M same-fixture projection. Explicit supplied price scenario with Decimal accounting; never default vendor rates. Tests exercise one full page, not actual paid inference or persisted end-to-end throughput. Existing SS-047 measures actual DB/persisted synthetic barrier separately. Real provider sample, mixed fusion/microbatch quality and concurrent DB+decoder benchmark remain pending. CI pending.

SS-038 aggregate workflow: PR smoke seeds 10 x 1,000 comments; explicit workflow_dispatch full=true seeds 10 x 1M (requires disposable runner capacity), with 10/50/100 concurrent API read/summary/enqueue/tenant denial. Records measured p50/p95/p99, resource and counts, and asserts baseline thresholds at concurrency 10, no duplicate jobs or actual charges. Full 10M run is not claimed until artifact available. Existing per-post and integrated mock-provider/private-storage workflows remain required; no paid throughput claim.

SS-041: use G6_ACTIVATION.md and pending evidence template; exact SHA-bound evidence consistency checker is not a release decision. Independent human and provider signoff required. Full 10M workload pending, as are real-provider and live UI acceptance.
