# 17 — Team workflow, agent handoff and decision register

## Read before changes

Start [handbook](README.md), [current state](02_CURRENT_STATE.md), [implementation plan](16_IMPLEMENTATION_PLAN.md), relevant subsystem, then inspect actual files, current main, DB revision and CI. Never treat earlier chat or stale docs as source of runtime truth. Identify task ID, dependencies, scope, acceptance, DRI. User wants changes properly merged into main after backend/frontend CI, not indefinite feature branches. Respect peer review and protected branches; if checks pending/blocked, state that honestly and do not claim merge.

| Role | Responsibility |
|---|---|
| M1 platform lead | schema, auth/security, infrastructure, budgets, Meta approvals, final integration |
| M2 connector engineer | Graph gateway, ingestion, webhooks, media, Social MCP, messaging |
| M3 AI engineer | A1/A2/A3, model registry, evaluation and inference queues |
| M4 evidence/RAG | policy sources/retrieval, evidence/cases, A4/A5, approval and Policy/Safety MCP |
| M5 frontend/QA | data-first dashboard, real scans/cases/reports/billing UI, accessibility, E2E |

Role placeholders, not verified named assignments. High-risk migration/security/billing/delivery require owner + domain review. No autonomous production actions from docs or tests.

## Task/PR template

ID, owner, dependency/status, problem and non-goals, inspected source/commit, API/schema/event changes, privacy/security/retention, budget/idempotency/failure, unit/integration/E2E/eval results, runtime evidence, rollout flag/backup/rollback, updated handbook/status/changelog. Use feature branch, narrow commits, PR, resolve conflicts, verify backend and frontend checks, merge to main (no force pushes), verify main SHA, provide pull instructions. If user asks docs only no application logic, DB or Meta changes.

## Decisions (accepted architectural direction unless noted)

| ADR | Decision / consequence |
|---|---|
| D01 | Private own-Page prototype first; public unrelated Page access separate external gate |
| D02 | Database-first persistent async data; live Meta viewer diagnostic only |
| D03 | PostgreSQL portable, S3-compatible objects, modular monolith + separate worker pools |
| D04 | Postgres durable queue + transactional outbox; external broker/cache optional by measurement |
| D05 | Incremental webhooks + reconciliation; provider usage budget mandatory; no completeness guarantee |
| D06 | A1/A2 independent versioned results, tiered routing/online and historical batches, A3 incremental; exact model selection via eval |
| D07 | Scope identity to authorized Page/workspace; no missing-ID reconstruction |
| D08 | A4 source-grounded evidence/PDF and A5 draft/review; manual export default, no unapproved delivery |
| D09 | Actual eligible provider cost +30% markup; model prices versioned, budget before call |
| D10 | Apply reviewed production SQL directly in Neon via authorized operator with backup/guards; owner need not execute migration commands; keep equivalent versioned migration for clean CI, no auto schema |
| D11 | 500K–1M per post target; synthetic benchmarks, not claims |
| D12 | Single handbook docs/engineering, preserve public legal URLs; old engineering docs recoverable from Git history |
| D13 | Accepted 2026-12-08: one-click Start Analysis, one historical Meta page up to 100 records per post, concurrent text/image/GIF/video lanes, durable terminal barrier before next historical fetch; separately bounded fresh event lane, current-version fencing, internal scheduler/diagnostics. Supersedes prior unrestricted ingestion-ahead and manual normal-user sync proposals. [Contract](18_UNIFIED_BATCH_WORKFLOW.md) |

## Open decisions and risks

| Risk / unresolved | Owner | Resolution / release gate |
|---|---|---|
| Meta limited ordinary commenter identity/public profile URL | M2/M1 | Test allowed fields and scope, manual verification fallback, public approval SS-040 |
| Deep pagination/rate limits/webhook payload/version | M2 | Verify current docs + controlled test; partial coverage, shared budgets |
| Provider media reuse and allowed retention/data transfer | M1/M4 | Review terms/consent/AI processing arrangements before persistence/media/AI; choose retention periods and deletion SLA |
| S3 provider/region/cost | M1 | Evaluate MinIO/local or managed S3 compatibility, data region, egress, retention; benchmark |
| Model IDs, actual prices/quotas, Banglish accuracy | M3/M1 | Verify provider registry and eval, no guessed prices |
| Bangladesh current law/intake/legal delivery | M4 | Primary official source register and review; manual export if unknown |
| WhatsApp approval, templates and windows | M2 | Official current docs and provider testing; defer if external |
| Million-comment throughput/cost and SLO | M1/M2/M3 | Synthetic workload and measured capacity; tune and document |
| Billing eligibility, FX/tax/payment, pricing sustainability | M1 | business/legal review and reconciled ledger |
| Credentials previously disclosed | M1 | rotate/reconnect safely, don't reproduce secrets; verify logs |
| Public legal pages prototype-only | M1/M4 | review/update before real persistence/media/AI public launch; preserve links |
| Multi-tenant RBAC, data deletion and recovery | M1 | negative tests, step-up, DSAR, restore drills before public launch |

## Change log

2026-12-24 · SS-016/017/018/020/026/027 · `feature/facebook-integration` from `37eac5d`. Optional reviewed text-only path through A1, A3 and local A4 draft download. Distinct model contract, explicit opt-ins, single key, bounded 429 retry and holds on uncertain receipts. Owner-only Linux filesystem replaces external report storage in this mode. Manual local retention cleanup required. Verified PostgreSQL workflow with mocked Meta/Gemini, PDF hash and cross-workspace denial, frontend tests and production build. No live credentials, transfers, delivery, migrations on external databases or deployment. See [quickstart](HACKATHON_QUICKSTART.md) for rollback and remaining live checks.

- 2026-11-28: original Phase 1–4 baseline auth/Meta/post/live comments and fictional scans, durable ingestion code.
- 2026-12-07: PR #8 documentation, #9 multimodal attachments and 0003, #10 video controls and refresh, #11 authorized streaming merged. Neon production updated via reviewed direct SQL with backup and verified counts. User confirmed local multimodal including video. Persistent real ingestion not live verified.
- 2026-12-07: architecture rebaseline at inspected commit `64338e179262e084ed57488dfeea9027a48dc3ba`: database-first, incremental sync, object storage, asynchronous AI model routing, costs and scale gates. Replaced obsolete engineering docs; public legal pages preserved. No application/schema implementation in documentation change.

- 2026-12-08: SS-002 read-only worker preflight, explicit disabled-by-default environment example and readiness tests added; live local/deployed worker activation remains pending. No production schema/flag changes.

- 2026-12-08: local worker and saved comment reload verified; Neon 1 completed job, 7 real comments, 0 duplicate groups. SS-008 code and additive 0004 DDL, versions, scoped outbox and sync state; runtime migration and parent capability test pending. No production writes in this PR.

- 2026-12-08: SS-009 database-first viewer, scoped status/timeline endpoints and 0005 filter index, bounded frontend navigation tests and disposable DB no-provider/authorization tests. Live migrations/browser smoke pending; no production writes in PR.

- 2026-12-08 SS-010 session revocation, strict origins, cancellation and owner-confirmed retention/deletion request workflow; 0006 additive SQL. Full purge, restore and credential rotation not claimed complete.

- 2026-12-08: SS-010 0006 applied directly to Neon, 29 tables, existing 37 comments unchanged. SS-043 0007 scoped cache and user-provided link provenance; opt-in provider check and mocked tests, live capability still pending.

- 2026-12-08: SS-043 merged #17 and 0007 applied directly to Neon; 37 comments and 6 authors preserved. G2 begins SS-006 shared app/Page Meta pacing and sanitized usage cooldown (0008), flag disabled until coordinated runtime verification. Weighted fairness and production load remain later gates.

- 2026-12-08: fixed SS-010 legacy/expired-cookie redirect regression. Login/register always accessible; protected routes retain missing-cookie gate; backend clears rejected /auth/me cookie; client performs one 401 redirect and no unauthorized retry; successful login clears cached workspace data and navigates once. Added routing regression and legacy-cookie login recovery tests. No schema change.

- 2026-12-08: SS-007 0009 bounded reconciliation windows, coverage, per-post scheduler and once-only cursor restart. Live gateway/version initialization verified by aggregate Neon read; no actual remote deletion inferred. No production schedule enabled; apply reviewed SQL after CI.

- 2026-12-08: owner revised product UX to one click with sequential historical batches and parallel modality pipelines. Re-reviewed all 18 engineering files and root guidance/legal pages; canonical 18_UNIFIED_BATCH_WORKFLOW.md and D13; new SS-050/051, dependencies/status updated. Live Neon read-only 0009, 31 tables, 38 comments/8 real all versioned, 9 versions/outbox, 6 completed jobs incl 3 windows, 0 duplicate groups, 1 enabled schedule, 2 gateway buckets. Window observations new=1 changed=1 unchanged=22. Scheduled-trigger proof still pending; no code/DB/Meta/config or legal page changes. Existing infrastructure kept; real AI/one-click UI not implemented yet. No reordering of historical fetch beyond accepted barrier without owner decision.

- 2026-12-08: after D13/PR #21, implement SS-051 partial transitional UI now, before barrier: single truthful preparation or bounded update action, plain status, optional saved view, advanced controls collapsed, real Page demo scan removed from primary flow; demo Page retained. No backend/schema or schedule changes. Full Start Analysis remains gated by SS-050/017/018.

- 2026-12-08: D13 code rebase, 0010 explicitly separates preparation from dormant analysis-controlled historical batches, scoped member/stage records and terminal barrier, active-post exclusion and revoke/purge safety. Tests use synthetic stage outcomes; no real AI or live run. Remaining SS-050 work recorded in roadmap. No deletion of existing prep infrastructure or data.

- 2026-12-11: SS-042 0011: signed GET challenge and POST callback, bounded body/fanout, raw HMAC validation, minimized per-opted-in-post durable deduplicated inbox, independent tenant scope, explicit local subscription, one leased hydration per post through shared gateway, current-state Graph read and checkpoint fence against active/recent history, transactional version/outbox persistence, disconnect/opt-out cancellation and local purge integration. Removal notification with ambiguous/unavailable read is retained for review, never inferred deleted. No provider subscription performed; HTTPS, pages_manage_metadata/pages_show_list and real feed payload/live permission test pending. Active analysis jobs defer event hydration until SS-050 fresh-lane integration; no real analysis activation. Terminal-event retention/replay UI and authoritative removal ordering remain follow-on verification.

- 2026-12-11: SS-044 0012: exact current comment-version media occurrence in existing comment_media, scoped content-addressed media_assets, derivative schema, transactional enqueue on persistence and existing-current metadata seed. Dedicated optional python -m app.media_worker, explicit private S3-compatible settings and per-connection retention requirement. CDN HTTPS allowlist, DNS public address pinning/TLS, no redirects, bounded streamed bytes/time, container MIME magic, SHA256 and MD5 upload integrity, conditional immutable upload and verified HEAD, tracked reservations, version/lease/credential fence, scoped dedup, retry/unavailable status, disconnect cancellation. Changed source fingerprint can requeue unavailable current occurrences; no stale version uses newer URL. No external storage provisioned or activated, no real binary transfer, no actual extraction/malware decoder or automatic orphan deletion; privacy purge refuses reserved/ready assets pending coordinated storage deletion, explicit retention/cleanup and provider compatibility checks. Tests use synthetic bytes and mocked S3; SS-045 secure playback next.

- 2026-12-11: SS-045: bounded page_media lookup for exact current-version occurrence and verified ready asset; saved image/GIF/video use same-origin /media/{id}/content, cookie/workspace/selected Page/current version/retention checks, computed private object key, MIME/size/hash metadata and exact single byte range validation, bounded stream and no public URL. Expired/disabled captured files never silently fall back to Meta; uncaptured records retain labeled transitional provider previews. Synthetic storage and range/tenant tests; actual bucket playback, stored thumbnail derivatives and live browser smoke pending. No schema change.

- 2026-12-11: SS-046 0013: scoped processing_tasks with exact-version and outbox/batch-stage FKs, unique deterministic envelope keys, transactional metadata-only outbox dispatch+ACK, explicit text/image/GIF/video/fusion pools, SKIP LOCKED claim, lease renewal and owner fencing, bounded retry/dead-letter and stale-version cancellation. Analysis stage envelopes are created atomically with batch membership; preparation events only create route envelopes. Fusion cannot claim until other stages are terminal. No public task mutation endpoint or model calls; stage success requires trusted transactional writer and terminal stage, member outcome/barrier remains SS-050. Optional separate dispatcher is off by default; consumer orchestration, fairness, operator dead-letter replay and production activation pending. Synthetic tests do not represent inference.

- SS-050: 0014 internal run ownership and bounded fresh lane, tested via synthetic fixtures only. Continue with SS-048/051, then fault/scale validation. For production changes, Neon branch quota can be handled by a verified separate snapshot rather than deleting existing recovery branches; restore drill remains outstanding.

SS-048 0015: transactional post statistics, current-version run outcomes (including stale), closed-batch counters, bounded selected-post progress polling with provider-reported totals separate from saved unique and observations, synthetic profile excluded. Migration seeds exact existing counts. Row triggers add write contention per hot post/run; verify throughput and migration duration at target scale before production expansion. No SSE needed for current bounded polling. Real result UI remains G3; no inference enabled.

SS-051: selected post cards consume precomputed progress; separate unique saved, available locally, provider reported estimate, current-version real run outcomes and terminal batch progress. No global percent from provider estimate. Read-only real-run UI excludes synthetic profile via API; active/paused owner disables preparation and scheduling controls. Existing diagnostic history/window and stored-page navigation preserved. No fake Start Analysis or writable run controls; authorized real launch, findings and controls remain SS-017/018. Browser smoke still pending.

SS-011: fault-injected page rollback after comment/version/media/outbox/statistics persistence, concurrent SKIP LOCKED claims and shared gateway budget, expired lease fenced even before reclaim, credential-rotation fence, pause during fetch leaves cursor unchanged. 0016 updates statistics freshness on same-type edits. Existing CI covers tenant access, CSRF, signed inbox replay, storage mocks, cursor expiry, dead-letter and sequential/fresh batch barriers. Live transport, real bucket cleanup, restore drill, hostile-load and real AI/evidence end-to-end remain operational/G3+ gates, not claimed tested.

SS-047 benchmark harness: guarded isolated local PostgreSQL 16 CI database, 100K/500K/1M cumulative synthetic comment/version/outbox fixtures, small mixed type distribution and null dates, actual auth/API first/filtered/deep keyset reads, progress and idempotent enqueue at 10 concurrency, query plans, and one actual 100-record synthetic stage/barrier run per size. Captures environment, p50/p95/p99, storage and stage wall time. No real Meta, storage or AI calls. Baseline results must be verified from scale CI artifact/logs before recording measured status; full 10M aggregate, media/AI and production network workloads remain SS-038/049.

- 2026-12-11: SS-047 failed scale run 48770321863 (p95 first page 486/2110/3703 ms at 100K/500K/1M; 500 ms target unchanged). The previous EXPLAIN used a different predicate from the real API: `NOT is_demo` versus `IS FALSE`. Use the partial-index-compatible predicate for the NOT NULL column and share the timeline statement between the API and benchmark, including the deep cursor query. Require the intended timeline index and no social_comments sequential scan at each scale. Keep bounded media lookup, tenant scope, cursor/null-date semantics and all latency thresholds. No migration or production configuration change; corrected measurements pending CI.

- SS-042 follow-up: owner/admin bounded status listing and explicit replay of review/failed signed events, same workspace/connection/post, selected Page/permissions, explicit origin, workspace lock and audit. Existing identity is reused, current Graph state rehydrated, no inferred deletion. Regression tests added; CI pending. #33/#34 merged and main CI 48777263624 passed; live provider and retention gates unchanged.

- SS-044 0017: add bounded owner media-retention review, opt-in exact-generation retirement, no fallback after expiry, reference guards and non-reused generation keys, conditional delete and tombstone retry/reconciliation. New migration must be reviewed and applied before capture/cleanup; no production schema, storage or flags changed. Existing live/provider approval and cleanup scheduling gates remain; Initial code CI 48957751507 and real S3/Chromium 48957751466 passed; bounded sweep and migration-aware scale CI pending. #36 Chromium/S3 isolated playback passed 48956745232 and merged; post-merge CI 48956992938 passed.

SS-012 0018: immutable verified model revision records (no seeded model or price), per-run/stage prompt/policy/extractor configuration, strict structured stage output, scoped immutable exact-version results and task/result receipts, fenced writes and complete-only context-compatible reuse. Real historical stage success requires a receipt; current result reads exclude synthetic and stale versions. Internal contracts only; no provider calls, real run launch, costs or production schema changes. SS-013 must attach metering and reservation before paid work; CI pending.

SS-013 0019: immutable versioned USD price snapshots and actual usage events, exact Decimal per-unit calculations, eligible 30% markup, atomic workspace/run maximum-charge reservations, dispatch latch, stale/ambiguous request reconciliation and scoped actual-cost receipt for fresh model results. Reuse needs no new cost event. Actual usage can exceed the estimate and is recorded rather than suppressed; run budget gate blocks further work. No default provider rates, real charges or payment/approval UI; tests use synthetic rates only. Live provider reconciliation, correction ledger, external price verification and real authorization/launch integration remain required. CI pending.

SS-012 merged #38 at aa0c5cf07415e84f2b8d4b322d86bab43e6c8869; CI 48959437754 (128 backend, 8 frontend), storage 48959437764 (2 tests) and scale 48959437738 (zero threshold misses) passed. Independent Copilot review unavailable; production schema/AI remain disabled.

SS-014: deterministic NFC and line-ending normalization, conservative Bangla/English/Banglish/mixed script hints (not classification), format/obfuscation signals, bounded same-scope comment/caption/parent input without author metadata, versioned context and input hashes. Strict A1 schema adds target/speech context/uncertainty and exact Unicode evidence offsets; truncated or necessary missing context requires partial/review. Context changes invalidate text/fusion reads and block stale dispatch/settlement. No model inference or automatic context-change requeue yet (SS-016/017); evaluation and thresholds SS-015. CI pending.

SS-015: small authored synthetic multilingual evaluation seed (dev/test split; no user data), frozen corpus hash and candidate provenance, strict evidence/identity validation, missing/invalid coverage, per-label precision/recall/F1/FPR, language accuracy, severe/review recall, legitimate-criticism false positives, injection label checks, optional calibration and latency. Offline evaluator only; no candidate performance or promotion claim. Independent annotation/adjudication, larger held-out corpus, approved thresholds, real candidate runs, spend and provider-policy verification remain required. CI pending.

SS-013 #39 merged e2b46a10ff6156d6ee43eb5cc2a644982fbf594b; CI 48960207840 (129 backend, 8 frontend), storage 48960207817 and scale 48960207860 passed after correcting SQL. SS-014 #40 merged 2827f310b789b837de7a10c932d50ed2669653be; CI 48960372790, storage 48960372724 and scale 48960372772 passed. Copilot review unavailable due to quota; live inference, paid calls and production migrations remain gated.


### SS-016 — gated single-comment online A1 adapter (partial)
Implemented fixed OpenAI Responses transport, strict schema, exact evidence validation, immutable approved model/policy/price/evaluation artifact, scoped owner transfer approval, disabled-by-default settings, pre-call budget reservation and dispatch latch, non-overlapping actual token accounting, and fail-closed ambiguous reconciliation. Mock transport only; no model selected, no external calls or prices seeded. `store=false` is not proof of zero provider retention. Actual evaluation, independent review, privacy/provider approval, model-specific live verification, microbatch allocation and provider Batch execution remain pending. SS-015 offline harness merged in PR #41 (CI and scale success); it does not establish model accuracy or promotion.

Provider contract references: https://developers.openai.com/api/reference/resources/responses/methods/create ; https://developers.openai.com/api/docs/guides/structured-outputs ; https://developers.openai.com/api/docs/guides/your-data .


SS-019 partial foundation: lease-fenced real-profile exact-version private media source lookup; ownership and retention checks, immutable generation key and MIME/size validation, complete streamed SHA-256 verification into a bounded private temporary file, source recheck after I/O. Offline corruption/scope tests and isolated S3 preparation/expiry smoke. No decoder, OCR, ASR, frame sampling, media result writer, fusion or provider calls yet; these require approved isolated decoders and evaluated providers. No activation or production schema changes.

SS-016 #42 merged at 4726dccf6e6b2b6574cdbd6c88c495630c61d23c; CI 48961697762 (136 backend), storage 48961697793 and scale 48961697877 passed. SS-019 initial draft CI 48962145388 and storage 48962145347 passed before integration with #42; rerun required.


SS-017/016 environment and scoped A1 execution: server-only AI_OPENAI_API_KEY (OPENAI_API_KEY alias when absent), key excluded from settings representation/serialization, placeholder and whitespace rejection; read-only `python -m app.a1_worker --check` does not validate remote credential or spend. Explicit workspace/job consumer of approved existing real runs; model/price/owner-transfer/budget checked before claim and dispatch, no model calls when disabled; terminal results reconcile the batch. Unresolved or already-paid attempts with missing results cannot be reclaimed for another paid call; operator reconciliation required. No public run launch, automatic global worker deployment, microbatch/Batch or A2 inference. Mock-only tests and CI pending. See G3_ACTIVATION.md.

SS-019 private input #43 merged c59c6aa930f2a78132a60edf7951d95e33f8805d; refreshed CI 48963934507 and private storage 48963934488 passed; A2 decoder/model execution remains pending.


SS-015 candidate evaluation CLI: no-network plan by default, fixed synthetic seed only, server env key, explicit execution and current reviewed per-token price snapshot, conservative complete-split direct spend cap, fsync journal before each request, actual token usage and bounded output, stop on ambiguous submission or exceeded estimate, no automatic resume/retry or model promotion. Mock-transport tests only; real model comparison and adjudication remain pending. CI pending.


SS-019 offline decoder foundation: full verified current-version asset bytes, Linux subprocess with scrubbed environment, rlimits, bounded temporary files/frames, Pillow 13.0.0 still/GIF compositing and timing, FFprobe/FFmpeg bounded visual sampling plus mono PCM audio extraction. Video always reports partial coverage and nominal sampling offsets, not exact PTS evidence; no OCR, ASR, vision inference, persisted derivatives or fusion yet. Tests use generated local PNG/GIF/MP4. Separate non-networked decoder deployment and security review still required; subprocess is not an OS sandbox. CI pending.

SS-017/016 env/worker #44 merged 8c7eac6c3b6aebe20dca79b670b1f7508d1300d7; CI 48964373013 (148 backend, 8 frontend), storage 48964372995 passed. No live calls; independent review quota unavailable.

SS-015 #46 merged 37e440ea6121252076eecb440d9a46d2cf1e2b82; CI 48965010935 (151 backend, 8 frontend) and scale 48965011045 passed. No real candidate scores or calls. Decoder #45 head 9a7b7df: CI 48964827843 (151 backend, 8 frontend), storage 48964827801 passed; scale 48964827860 attempt 1 failed one enqueue p95 at 500K (593.813 ms > 500 ms). At 1M enqueue p95 145.226 ms, all timeline plans used expected indexes; cause not established. Same-SHA rerun requested; unchanged acceptance targets and integration rerun required.


SS-019 visual adapter 0021: separately approved A2 model revision, per-frame image token upper bound, current online price and scoped owner media transfer; explicit disabled-by-default env switches and decoder isolation gate. Sends only bounded re-encoded frames as data URLs plus bounded context through fixed Responses endpoint; no storage IDs/keys or raw audio/video. Structured frame observations and model-read visible text are unverified, not independent OCR; persisted server-generated manifest includes source/decoder/frame hashes and nominal video offsets. Source/context checked before reservation, dispatch, commit, reuse and current reads; expiry hides media result. Actual non-overlapping token usage, ambiguity and budget fencing shared with A1. Sampled video and untranscribed audio remain partial/review; ASR, independent OCR, fusion, worker and model evaluation still pending. No live calls, prices or approvals seeded. Mock HTTP and disposable S3 tests only. Official API references verified: https://developers.openai.com/api/docs/guides/images-vision?api-mode=responses and https://developers.openai.com/api/reference/resources/responses/methods/create . CI pending.

#45 merged fb665d12dea5f82355a07e650aefee80f789076a; CI 48965517944 (154 backend, 8 frontend), private storage 48965518009, scale 48965517975 all passed (zero threshold misses). No threshold relaxation; initial 500K enqueue miss recorded above. Main CI 48966791219 passed.


SS-019/017: deterministic local fusion of only current, scoped and terminal real modality receipts, explicit versioned internal rule registration, no additional provider call/charge, stable harm/coverage/review combination, result ID provenance and revalidation on read. Fresh lane now enforces the real receipt gate as well as historical. Scoped A2 per-modality worker waits for capture (pending/running/retry), checks approved model/price/transfer/budget, claims exact task ID, and reconciles terminal results; local fusion uses the existing batch barrier. No automatic global execution or public launch; independent OCR/ASR and real candidate evaluation remain pending. CI pending.

#47 merged 310796fa778ac8da24e45b24b9bc5dc648e0e10b; CI 48967259617 (157 backend, 8 frontend), private storage 48967259656 and scale 48967259666 passed. Independent review unavailable. No provider calls or production migrations.


SS-017 internal coordinator: explicit off-by-default real run flag, authorized owner and selected retained Page/post, all four current reviewed model/price/transfer approvals and finite workspace/run budget. Transactional idempotent run creation, versioned fusion config and audit, separate scoped history/fresh/text/image/GIF/video/fusion consumers. Ordinary ingestion stays preparation-only and the synthetic test path cannot claim real runs. Monitoring requires an existing enabled webhook subscription; no automatic subscription or public UI launch. Test uses mocked Graph/Responses and disposable DB with two sequential pages plus a fresh batch; live provider, complete media coverage, multi-post scheduler/fairness, run controls and UI remain pending. CI pending.

#48 merged 1aef811dcd789ebc23fde08d73a8d4968099a076; CI 48967955397 (159 backend, 8 frontend) and private storage 48967955392 passed. Independent review quota unavailable. No production activation.


SS-017/018: real owner-only start API using explicitly configured reviewed model UUIDs, finite run cap and optional approved monitoring; pause/resume/stop controls, scoped budget/progress and exact-version result reads. Separate bounded round-robin consumers per pool, scoped webhook hydration in fresh lane; no public activation by key alone. All flags default false. #49 merged cb5d59b92872d102c4c31b8b1ff60717ae526265 after CI 48968685876 and storage 48968685897 passed. Browser UI and live deployment remain separate. CI pending.


SS-018 browser wiring: real per-post approved Start Analysis with explicit finite cap and optional monitored scope, status and actual/reserved/cap USD, pause/resume/confirmed stop, on-demand current-version result details within bounded saved-comment browser; old retrieval controls advanced-only and demo remains distinct. No fabricated result for missing key or stale input. Tests cover action/read-state logic and existing backend launch tests; full browser end-to-end/live service deployment pending. CI pending.


SS-020 0022: asynchronous real incident projection with scoped stable-provider-author/category/week grouping, unknown/uncertain comments isolated, unique current member per comment and incremental count/version/reopen updates. Exact latest real result/fusion receipt, bounded queue and periodic context/retention recheck, evidence revalidated on read. Owner/admin optimistic review transitions with actor/reason history. No inferred identity or legal verdict; no additional paid contextual A3 model. No production migration or activation. CI pending.

#50 merged eed1cb7f4c96299f1755cf1d8962533a934e8ef7 (CI 48969960669, storage 48969960697); #51 merged 9eb2f72cb011f040eff720c03e499bd700d32da8 (CI 48970122255, storage 48970122211; 160 backend, 10 frontend). No production activation.


SS-021: real Cases screen uses selected authorized Page and bounded incident/evidence pages, original current-version comment text and same-origin retained media only, optimistic reviewer transitions and correction reasons. No fictional client-generated cases for a real Page, no external action; demo scans separate. CI pending.


SS-049 offline adapter/decoder throughput harness: generated PNG/GIF/MP4, actual bounded A1/A2 request/response validation and mock HTTP usage, independent bounded pools and a simulated sequential page barrier, per-pool wall and p95, throughput and 1M same-fixture projection. Explicit supplied price scenario with Decimal accounting; never default vendor rates. Tests exercise one full page, not actual paid inference or persisted end-to-end throughput. Existing SS-047 measures actual DB/persisted synthetic barrier separately. Real provider sample, mixed fusion/microbatch quality and concurrent DB+decoder benchmark remain pending. CI pending.


SS-019 independent media signals: bounded Tesseract English/Bengali OCR on verified sampled frames (dedup by frame hash), local whisper.cpp speech transcription of bounded extracted WAV with reviewed SHA-256 weights, timestamp/size validation, fail-closed partial coverage, independent unverified machine readings in prompt and persisted manifest. No new provider cost, no runtime weight downloads. Optional isolated deployment requires installed OCR/ASR and reviewed model weights; actual ASR quality/weight smoke remains external. New prompt/extractor revisions require fresh model approval. CI includes real generated-image OCR and mocked ASR contract. No production activation. CI pending.


SS-016 online microbatch: separately evaluated/approved same-history-context short text groups up to 25; fresh lane and incompatible/long inputs keep independent online calls. One durable dispatch latch for all group reservations, one actual provider receipt, exact integer per-unit allocation and explicit shared ledger provenance, independent validated output per comment/version, missing/duplicate output fails affected item without invented usage or automatic repeated paid call. Default size 1; new prompt revision requires approval. Asynchronous provider Batch and stronger-model escalation remain separate. CI pending.


SS-016 asynchronous historical Batch API: separately approved scoped transfer including provider file retention, current batch-mode price, bounded JSONL with per-reservation custom IDs, durable upload/create latches and exact remote identity, poll/restart and stopped-run reconciliation, actual per-item usage, expired non-executed item retry, ambiguous holds and explicit adopt of lost create receipt, short file expiry plus verified deletion. Optional disabled route; online fresh work remains independent. Official provider Batch/Files reference verified 2026-12-12. Missing/uncertain provider receipts are not silently resent. Offline tests; live provider smoke pending. CI pending.

SS-016 async DB integration: three independently billed historical items, actual mock Batch HTTP upload/create/status/output/error/delete, original leases expired before polling, exact two completed results, explicit non-executed expiry retry at online rate, no next historical fetch before terminal results, cross-scope poll refusal. PR #55 merged dbfd023cd4b5ca12f4d61452a74c07bb89af256d: first scale enqueue 787 ms at 500K missed target; unchanged rerun 48972167980 passed, standard CI 48972168064 and storage 48972168035 passed. No threshold changes. CI pending.


SS-016 stronger-model escalation: separately reviewed primary/stronger route pinned in the real run configuration, one additional individually reserved and metered request for uncertain/serious/context-heavy results, both validated assessments and actual usage links persisted, conservative disagreement handling and explicit partial review if blocked/ambiguous. Default disabled; no guessed stronger model. Applied to individual, microbatch and asynchronous terminal results; bounded groups when escalation enabled. CI pending; actual model evaluation and approval remain external.

SS-016 escalation integration covers two actual mock provider model identities and separate exact ledger receipts, conservative disagreement, one benign item without escalation, and a bound-but-disabled item remaining partial. #56 merged 05141e8d661d7369a161acc6e1b83b1261f6fb9e (CI 48972682619, storage 48972682582, scale 48972682585 all green). #57 merged 2f9ecd36a1e0bde9a86fec855061e5253d185708 (172 backend / 11 frontend, CI 48973680131, storage 48973680101, scale 48973680087 passed). No activation.

SS-015/049: budgeted synthetic text candidate runner supports --batch-size 1..25 using actual eligible same-context adapter bodies; incompatible items stay single; exact per-request spend and independent output coverage, with single/batch candidate reports compared against identical adjudicated corpus and reviewed thresholds. No paid execution or real accuracy claims in CI.

SS-022: extend authoritative evidence cases/items with exact incident, comment-version and result scope; selected immutable manifests, sanitized original links, scoped author/context, retained binary descriptor/hash, idempotent case request, bounded reads and custody audit. Expired data hidden and requires privacy operator disposal; no retention extension or external submission. Actual binary preview and report review follow G4. CI pending.

SS-023: official public source/version register, explicit rights, source and transcription hashes, dated applicability, review/withdrawal lifecycle with two operator attestations, bounded local import. Research candidates verified 2026-12-12 include Act 81 and Act 99 (section 20 omitted), historical ordinance distinguished. No corpus approval or external submission permission inferred; full capture/rights/domain review pending. CI pending.

SS-024: exact Unicode legal section spans, source-bound versioned index, PostgreSQL simple FTS and optional 1536-dimensional pgvector HNSW + reciprocal-rank fusion. Standard CI uses pgvector PG16; other environments without extension explicitly use lexical-only retrieval. Operator supplies reviewed embedding manifest and same-model query vector; no invented vectors or private evidence in shared index. Bounded historical applicability and freshness, index approval required. Automatic embedding provider selection/generation and actual Bengali retrieval quality remain activation gates. CI pending.

SS-025: exact source/version/chunk/hash/Unicode quote validation on every retrieval; current approval/freshness/date filters, unreturned or duplicated citations rejected, ambiguous versions/no sources abstain, retrieved text never executed. Bounded authenticated public policy API and offline reviewed recall/citation/abstention metrics. Exact text is not proof of legal relevance; substantive interpretation and real adversarial quality evaluation require domain review. CI pending.

SS-026: durable local and optional actual paid A4 report jobs, exact selected evidence/source citation manifest, scoped approved model+transfer, per-request maximum and shared workspace reserve/actual ledger, ambiguous no-resend, structured bounded reference selection only, escaped Bengali-capable PDF with page numbers and hashes in private object storage, immutable report version and authorized exact download. No external action or legal verdict. CI and storage/PDF tests pending; real model and legal corpus activation pending.

SS-026 tests include actual Bengali PDF font embedding and extraction, immutable bytes and versions, scoped download and anonymous S3 denial, real A4 request adapter with mock HTTP and exact shared workspace charge; no actual paid calls. Expired submission latches become explicit ambiguous holds; active case job unique, no concurrent version race. Policy reduction clamps effective snapshot retention. CI pending.

SS-027: Cases screen selects exact current incident evidence, opens scoped immutable case, previews retained snapshot media through full-hash verified private streaming, prepares local/approved A4 draft with user note/date/public legal terms, job progress, report version preview/comparison/download and exact hash-bound internal review. New version supersedes earlier review; no external delivery. UI permission and selection tests, optimistic review and cross-tenant tests. CI pending.

G5 decision: Telegram-only delivery of minimal notifications/feedback; WhatsApp SS-031 deferred. Final approval remains deterministic step-up web flow, not chat text. SS-028 first slice adds scoped typed read-only logical tool gateway; tests pending. No production activation or live model calls.

SS-029 first slice: A5 durable local and optional approved paid reference turns, scope and context recheck, separate approval/actual meter, bounded question retention and ambiguous submission hold; no autonomous actions. CI pending; activation and revision integration pending.

SS-030 first slice: Telegram only, two-step private linking, webhook authentication/dedup, durable minimal notification transport, finite known rate-limit retry/ambiguous hold, opt-in/out and feedback UI. CI pending; no actual bot traffic or provider setup.

SS-032: bounded report revision threads with immutable base, exact scoped feedback, editable proposal hash and atomic new A4 job. Web-only MCP action catalog separated from A5 read-only execution. CI pending.

SS-033: exact manual PDF package and password step-up, session-bound expiring consent, revocation and append-only export/self-reported receipts. No provider or official delivery integration; manual export remains default. CI pending.

SS-034: web package preview, step-up confirmation, revocation, browser hash verification and export history; self-reported outcomes explicitly distinguished from provider receipt. UI state tests added. CI pending.

G5 integration hardening: bounded natural-language read-only topic suggestion, explicit context confirmation, retained turn history, deterministic answer and typed action UUID parsing. No live activation. CI pending.

SS-035: G6 gate, unified actual and held financial records, exact decimal owner cap and append-only statement reviews/adjustments, cross-agent receipt identity. No production migration, final tax invoice or payments. CI pending.

SS-036: real owner billing UI and decimal/date state tests, no fake prices/payment. CI pending.

SS-037: opt-in redacted health sampler and alerts, bounded API process latency, throttled worker heartbeats, disposable PG backup/restore drill. Production observability transport and coordinated object restore pending. CI pending.

SS-038: isolated aggregate harness and explicit full 10M job, bounded scope/latency tests, redundant enqueue audit/reload optimization. No scale threshold changed. CI and full aggregate result pending.

SS-039: opt-in auth throttling, bounded login input, modern privacy dependency review and owner UI; atomic revision expiry and active A4 actor check. No external legal or deletion signoff. CI pending.

SS-041: exact-commit release evidence bundle consistency checks and optional read-only environment checks, distinct private/public required gates, no approval or deployment. Added private-object disposable restore and A5 actual ledger assertions. CI pending; actual release signoff external.

Gemini free-demo decision: one project, multiple credential replacements only for explicit invalid key, shared caps and ambiguous hold, synthetic fixtures only, original real OpenAI pipeline unchanged. No real-data activation or quota bypass. CI pending.

Private demo no-card alternative: keep unpaid Gemini synthetic; real data optional evaluated loopback local model (Ollama) with no cloud, digest check and zero vendor-rate internal ledger; A4/A5 deterministic local modes. Read-only schema and mapping audit, no production schema changes. CI pending.

Local provider CI correction: new forward 0037 approval allowlist migration and isolated audit fixtures; no weakening of global readiness or approval scope. CI pending.

Storage decision: preserve S3 default, optional authenticated Cloudinary REST backend with account-fingerprinted keys and full SHA verification; no implicit object migration or public delivery, operator-reviewed deletion. CI pending.

Scale CI configuration decision: isolated PostgreSQL max_wal_size=4GB to reduce fixture-induced checkpoint contention, verify actual setting and retain fsync, synchronous_commit and full_page_writes; no relaxation of performance gates. Report environment with measurements; production performance not inferred.

Owner requested minimal local setup. Default template is local credentials profile; advanced configuration separate. Real retrieval and synthetic live Gemini demonstration distinct. No automatic approvals or DB migration. CI pending.


2026-12-15 — Private hackathon: add explicitly billing-confirmed Gemini adapter to existing A1/A2 pipeline. Preserve model/transfer/budget approvals, no data on unpaid path, no automatic retries, no production activation. CI and live verification pending.

2026-12-15 — Owner requests personal-email trial simulation. Local-only Gmail SMTP with explicit exact-version/recipient/send approval and no automatic retry. Manual official export retained. No real credentials or mail sent in tests.

2026-12-15 — Hackathon serial scheduling and automatic incident drafts: preserve free diagnostic key list; separate billed credential, one local scheduler, DB-backed pacing/ambiguous hold, case drafts only after terminal marked runs. Human approval and separate exact PDF send confirmation unchanged. No automatic official submission or unverified identity claims. CI/live pending.

2026-12-15 — Free real-content trial requested. Owner must review actual stored controlled content; raw identifiers remain local, no re-fetch/monitor, media hashes fenced, no quota bypass. Separate local consent and model registry entries, advanced approval contracts retained. CI/live pending.


2026-12-15 — README architecture/status refresh (documentation only). PR #88 merged at cb65f03 at owner request before CI finished; subsequent main CI 49606472655 passed. Scale retry 49604101564 missed 500K enqueue p95 639.146 ms against 500 ms; waiver applies only to hackathon merge, not advanced acceptance. Benchmark retained. Neon read-only check 0039 / 103 tables / zero unvalidated constraints. Documented separate local/advanced paths, the hosted runtime gap, limited owner-reviewed free input, grouped reports, personal SMTP trial and open live evaluation/approval gates. No application, schema, environment, provider or benchmark changes. See root README and updated current state/tracker.
