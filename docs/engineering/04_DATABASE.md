# 04 — PostgreSQL schema, data management and evolution

## Authoritative current schema (not a proposed fresh redesign)

Baseline SQL: [database/SafeSphere_AI_Database_Schema_v1.sql](../../database/SafeSphere_AI_Database_Schema_v1.sql) creates 22 app tables. [0001](../../backend/alembic/versions/0001_baseline.py) is an empty imported-schema stamp; [0002](../../backend/alembic/versions/0002_comment_ingestion.py) adds durable queue, author_display_name and indexes; [0003](../../backend/alembic/versions/0003_comment_attachments.py) adds nullable JSONB attachment_metadata. Current verified production revision: 0009_reconciliation; 30 app tables + alembic_version. See [current state](02_CURRENT_STATE.md) for live counts. ORM only maps subset. Source SQL plus ordered reviewed revisions are truth, not this conceptual plan.

| Existing tables | Purpose / actual state |
|---|---|
| users, workspaces, workspace_memberships | Account and tenant |
| oauth_states, social_connections | OAuth state, provider and encrypted token |
| social_posts, social_authors, social_comments | Post metadata, scoped author, text/comments and attachments |
| comment_ingestion_jobs | Durable per-post queue/cursor, new/changed/unchanged observations, mode/budget/restarts/coverage |
| post_sync_state, post_sync_schedules | Historical/window checkpoints, opt-in bounded schedule |
| comment_versions, outbox_events | Immutable content snapshots and transactional events (dispatcher pending) |
| auth_sessions, data_deletion_requests | Revocable sessions and reviewed local data lifecycle |
| meta_rate_buckets | Shared hashed app/Page/credential pacing and cooldown |
| comment_media | Existing asset metadata fields, NOT active binary storage |
| scans, scan_posts, scan_findings | Current simulated scan; future real scan needs separate version-aware workflow |
| incidents, incident_findings | Existing scan-based grouping; expand for continuous monitoring |
| evidence_cases, evidence_items, report_versions | Schema only, no real case/report service |
| ai_model_runs, usage_ledger | Existing basic token/units records; not monetary billing |
| audit_logs, notification_events, moderation_actions | Audit and future notification/moderation records |

### Core current keys and relationships

workspace -> connection -> post -> comment; comment may reference author and parent comment. Scoped composite FKs protect workspace/connection/post; all API access must also authorize. Unique connection/provider post; partial unique (connection_id,provider_comment_id) and (connection_id,provider_author_id) where provider ID non-null. Never synthesize missing author ID. Current comment fields: id UUID, workspace_id, connection_id, post_id, author_id nullable, parent_comment_id nullable, provider_comment_id, comment_text, author_display_name, attachment_metadata, content_type (text/image/gif/video/mixed/unknown), language_hint, permalink, published_at, captured_at, source_status, is_demo, created_at. Parent linkage uses exact provider parent ID when supplied (opt-in field, live permission verification pending). 0004 adds first/last seen, parent_provider_id, content_hash and current_version. Current media table has comment_id, workspace_id, media_type, source_url, storage_key, MIME, size, duration, SHA-256, captured/retention timestamps. Extend, don't create redundant second comment-media table.

## Proposed schema evolution (requires reviewed SQL, not yet applied)

Each entity below has UUID PK or documented composite key, workspace scope except approved public policy/pricing catalog, created/updated timestamps and appropriate FK/delete semantics. Use UTC TIMESTAMPTZ, BIGINT counters, NUMERIC/Decimal money. Add constraints after backfill/check; define precise physical DDL in PR.

| Entity / action | Required columns or logical key | Invariant |
|---|---|---|
| Extend social_posts | monitoring status, reported count timestamp | reported count not authoritative accessible count |
| Extend post_sync_state (exists) | post/workspace/connection unique; mode, watermark, cursor, coverage, last success, next due, generation, error, counters | separate historical checkpoint from incremental watermark |
| Extend social_comments (0004 core exists) | provider_updated_at if available, availability/deletion time, stale-event fence | no downgrade by stale event; preserve nullable source fields |
| Extend comment_versions (exists) | comment_id, version, text snapshot, attachment fingerprint, context/provenance, captured_at, retention_until | immutable necessary revisions; unique comment+version; do not keep all edits forever |
| Extend social_authors (0007 cache exists) | authorized retained avatar asset if needed, reviewed provenance; user-supplied link is unverified | no guessed URL, no name-only linkage |
| media_assets (new) | workspace, SHA-256, object key, MIME, size, width/height/duration, processing status, capture quality, retention | unique within authorized scope by hash; private object references |
| Extend comment_media | asset_id, comment_version, attachment slot/key, provider target/type, download state, error/next retry | one occurrence reference per version/attachment; no lost provenance |
| media_derivatives (new) | asset, kind, processor version, parameters hash, storage key/hash/time | idempotent extraction; retain only needed derivatives |
| webhook_events (new) | provider, connection/event key, payload ref/hash, signature status, observed time, retry state | verify before durable ACK; dedup; minimized retention |
| Extend outbox_events (exists) | workspace, type, aggregate ID/version, event key, payload refs, attempts, available_at, lease, dispatched_at | same txn as source update; unique event key |
| analysis_runs (new, SS-050) | scoped run, state, generation, history cursor, active batch ID, monitor flag, pause/budget state | one active run per authorized post, durable start idempotency |
| analysis_batches (new, SS-050) | run, sequence, lane, input/output cursor, membership and terminal counts, barrier state, lease/fence | one open historical batch per run; next page only after terminal barrier; fresh lane independent and bounded |
| analysis_batch_members (new, SS-050) | batch, comment/version, expected stages, outcome, supersession pointer | unique membership; terminal exactly once; no duplicate progress |
| analysis_stage_jobs (new, SS-050) | member or reusable work key, modality/stage, retry/lease/fence, terminal status, result reference | independent concurrent modality work; idempotent stage effect |
| current_analysis_projection (new) | comment, current version, context/config hash, result ID, pending/partial/current status | conditional promotion only if exact current input/version matches; old result stays historical |
| analysis_jobs (new; reconcile with SS-050 stage schema rather than duplicate queue) | workspace, comment/version, context hash, stage, policy/model config, priority, lease/retry, budget reservation | idempotent work key; no raw prompts in queue |
| analysis_results (new canonical per-stage results) | comment/version, context hash, model/prompt/policy/extractor versions, labels, severity, coverage, reason, run_id | reusable result independent of scan; scan_findings becomes per-scan reviewed projection |
| Extend ai_model_runs | provider call IDs, input/output unit details, result status, provider batch IDs | track actual calls, not just logical jobs |
| Extend incidents/incident_findings | continuous scope or new monitored incident projection; type/time/group key; reviewer state | preserve current scan FK contract until migration; no cross-tenant or name-only groups |
| post_statistics (new) | workspace/post, counts by source/analysis/label/coverage, updated_at | idempotent deltas and reconciliation |
| policy_sources/source_versions/chunks (new) | issuer URL, language, effective/repeal dates, hash, reviewer, source section/page, text/embedding version | only approved corpus retrieved |
| Extend evidence_cases/items/report_versions | snapshot version, provenance, hash manifest, state and immutable rendered artifact | original captured bytes distinct from derived output |
| report_approvals, delivery_attempts (new) | actor, report hash, recipient, attachment hash, expiry, status/idempotency/receipt | approval invalid on any package change |
| message_links/inbox/conversation_turns (new) | verified binding, event ID, state, expiry, permitted context refs | no secret/PII in logs, dedup |
| model_registry/pricing_catalog/cost_events/budget_reservations (new) | immutable price/version and provider request, measured units, Decimal amounts, reconciled status | actual charges once, spend reservation atomic |
| invoices/invoice_lines/payment_events (later) | accounting and correction refs, provider event key | immutable auditable ledger |
| retention_policies/deletion_jobs (new) | scope, retention class, expiry, workflow state, legal/provider exception | purge DB, storage, cache, search, backups per policy |

## Transactions and indexes

Upsert page, versions, batch membership, expected work and outbox/checkpoint atomically. The persisted provider cursor is not permission to fetch again: release next historical page only in atomic barrier transition after all member outcomes terminal. Count unique current comments separately from observations, versions and stage attempts. Fence stale results by exact current comment version/context/config; on edit mark current projection stale/pending until replacement completes. See [unified workflow](18_UNIFIED_BATCH_WORKFLOW.md). On conflict update only authoritative newer observed fields; if missing from a response, distinguish unknown from removed; don't blindly overwrite valid provenance. Compute canonical content fingerprint excluding expiring signed URL parameters; media binary hash after download. For revisions/context, new analysis job only if fingerprint/version changes. Race between webhook and backfill resolved with provider ordering where supported, reconciliation otherwise. Distinguish fetched rows/unique/new/changed/unavailable; current comments_fetched is processed/upsert count, not guaranteed unique.

Retain current partial unique keys and scoped FKs. Add measured composite indexes for tenant/post timeline (published_at DESC NULLS LAST, id DESC with compatible cursor semantics), tenant/author/time, review filters, active job due time, outbox pending, expiry. Use cursor tuple including null strategy, not OFFSET; 0004/0005 already implement chronological and type-filter indexes. Example existing index (do not recreate):
```sql
CREATE INDEX ix_comments_post_timeline ON social_comments
(workspace_id, post_id, published_at DESC NULLS LAST, id DESC)
WHERE is_demo = false;
```
Existing index; validate query plans under synthetic scale. Avoid indexing entire JSON unnecessarily; no Base64/video in DB. Read summaries from aggregate rows, reconcile exact counts asynchronously. Track vacuum/analyze, WAL, index growth, connection limits and queue bloat; partition only with evidence and plan to preserve global dedupe/FKs. Shared DB + tenant scoping initially; consider RLS with tested pool/session context later.

## Schema change procedure (owner prefers direct SQL)

1. Identify exact database/branch and current revision; inspect actual columns/indexes/constraints, count data and back up. Never rerun baseline SQL on existing DB.
2. Author reviewed versioned SQL and equivalent manual Alembic revision for repeatable clean CI. No autogenerate/create_all; apply additive changes first, backfill boundedly, validate constraints/indexes, then flip feature flag.
3. Production: direct reviewed SQL transaction through Neon or later PG. Guard expected prior version and schema; apply equivalent DDL; update alembic_version only after verification in transaction. Concurrent index DDL has separate nontransactional procedure; do not put it in a transaction. Stop workers if necessary; no silent destructive changes.
4. Verify version, counts, constraints, integration smoke; record evidence. Roll forward or restore with owner approval. Fresh DB: import baseline once, stamp 0001 and apply revisions (or equivalent ordered reviewed SQL); never stamp head over missing DDL.
5. Provider migration: backup/export or replication, schema extensions/collation/roles, checksums and counts, read/write smoke, cutover and rollback. No hardcoded Neon APIs in business logic.

## Applied revisions 0004–0009
[Reviewed DDL](../../backend/alembic/versions/0004_comment_versions.sql) and equivalent [migration](../../backend/alembic/versions/0004_comment_versions.py) add first/last observation, provider parent reference, content fingerprint/version; scoped post_sync_state, immutable comment_versions, pending outbox_events, job new/changed/unchanged counters and timeline/parent indexes. Legacy jobs have NULL breakdown (unknown), existing real comments version 0 until reobserved; no mass rewrite. Stable target ID or normalized media resource path excludes rotating signatures; not a binary hash. Only final current version emits an event for legacy initialization. History cursor remains separate from future incremental state. Parent capture uses optional FACEBOOK_COMMENT_PARENT_FIELD_ENABLED after real Graph verification; no guessed parent. No dispatcher/AI, delta sync, automatic erasure or external calls introduced. 0004 applied directly in Neon; all versions/outbox written transactionally with cursor. Downgrade destructive history is deliberately refused; use reviewed forward fix or approved restore. Backfill and indexes require measured maintenance window on large DBs.

SS-009 [0005_comment_filter_index.sql](../../backend/alembic/versions/0005_comment_filter_index.sql) adds scoped content-type chronological index. Both revisions CI-tested and applied directly in Neon with backups.

SS-010 0006 auth sessions and data lifecycle, SS-043 0007 author cache, SS-006 0008 shared hashed Meta budget buckets (next allowed/cooldown/usage/counters) are additive reviewed SQL files adjacent to migration code. 0006–0008 applied directly with backups and counts verified. 0009 adds sync_mode/page_budget/cursor_restarts/coverage, separate last_window_success_at and post_sync_schedules. Latest observed 8 versioned real comments, 9 versions/outbox rows, 3 completed windows, one enabled schedule. Proposed run/batch barrier schema above is not applied; no physical DDL in this documentation change.

## 0010 batch foundation (D13, reviewed additive SQL)
Adds execution_kind and analysis_partial to comment_ingestion_jobs, awaiting_analysis active state, scoped job uniqueness, single-open-batch constraint and three new tables: analysis_batches (job/page sequence), analysis_batch_members (exact scoped comment version), analysis_batch_stages (required modality/fusion/unknown-media status). Existing jobs retain preparation classification; no fabricated old batches or outcomes. No stage results or model costs written. Physical DDL in backend/alembic/versions/0010_batch_foundation.sql. Deployment after CI and guarded direct Neon SQL; check old processes before any future analysis activation.

## 0012 private media
SS-044 0012: exact current comment-version media occurrence in existing comment_media, scoped content-addressed media_assets, derivative schema, transactional enqueue on persistence and existing-current metadata seed. Dedicated optional python -m app.media_worker, explicit private S3-compatible settings and per-connection retention requirement. CDN HTTPS allowlist, DNS public address pinning/TLS, no redirects, bounded streamed bytes/time, container MIME magic, SHA256 and MD5 upload integrity, conditional immutable upload and verified HEAD, tracked reservations, version/lease/credential fence, scoped dedup, retry/unavailable status, disconnect cancellation. Changed source fingerprint can requeue unavailable current occurrences; no stale version uses newer URL. No external storage provisioned or activated, no real binary transfer, no actual extraction/malware decoder or automatic orphan deletion; privacy purge refuses reserved/ready assets pending coordinated storage deletion, explicit retention/cleanup and provider compatibility checks. Tests use synthetic bytes and mocked S3; SS-045 secure playback next.

## 0013 processing queue
SS-046 0013: scoped processing_tasks with exact-version and outbox/batch-stage FKs, unique deterministic envelope keys, transactional metadata-only outbox dispatch+ACK, explicit text/image/GIF/video/fusion pools, SKIP LOCKED claim, lease renewal and owner fencing, bounded retry/dead-letter and stale-version cancellation. Analysis stage envelopes are created atomically with batch membership; preparation events only create route envelopes. Fusion cannot claim until other stages are terminal. No public task mutation endpoint or model calls; stage success requires trusted transactional writer and terminal stage, member outcome/barrier remains SS-050. Optional separate dispatcher is off by default; consumer orchestration, fairness, operator dead-letter replay and production activation pending. Synthetic tests do not represent inference.

SS-048 0015: transactional post statistics, current-version run outcomes (including stale), closed-batch counters, bounded selected-post progress polling with provider-reported totals separate from saved unique and observations, synthetic profile excluded. Migration seeds exact existing counts. Row triggers add write contention per hot post/run; verify throughput and migration duration at target scale before production expansion. No SSE needed for current bounded polling. Real result UI remains G3; no inference enabled.
