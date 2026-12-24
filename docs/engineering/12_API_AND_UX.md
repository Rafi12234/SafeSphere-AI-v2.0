# 12 — API contracts and database-first user experience

## Existing routes (inspect actual code before changes)

Backend FastAPI paths; Next.js /api prefix rewrites to BACKEND_INTERNAL_URL. All authenticated nested IDs must be checked server-side. Current OpenAPI/generated frontend types may lag source.

| Method / path | Current behavior |
|---|---|
| GET /health, /health/db | service/DB health |
| POST /auth/register, /auth/login, /auth/logout; GET /auth/me | cookie auth |
| GET /facebook/connect, /facebook/callback, /facebook/connection | OAuth and selected connection |
| POST /facebook/select-page; DELETE /facebook/connection; POST /facebook/demo-connect | selection/revoke/fictional connect |
| GET /posts; POST /posts/sync | stored posts, controlled sync |
| GET /posts/{post_id}/comments?after= | LIVE Meta page, not saved |
| GET /posts/{post_id}/video-stream?ticket= | authorized video CDN proxy |
| POST /ingestion/jobs | 202, post_ids max 25, mode history/window, page_budget; active job reuse; internal target |
| GET /ingestion/jobs, /ingestion/jobs/{job_id} | job status and processed count |
| GET /ingestion/posts/{post_id}/comments?limit=50&cursor= | DB chronological keyset, content_type filter, max 100, legacy after_id anchor supported |
| GET /ingestion/posts/status; PUT /ingestion/posts/{id}/schedule | scoped state, latest job and opt-in bounded schedule |
| GET /authors/{id}; POST /authors/{id}/refresh; PUT /authors/{id}/manual-profile | scoped metadata/cache, permission-gated avatar, manual unverified link |
| GET /lifecycle/connections/{id}; PUT /lifecycle/connections/{id}/retention; POST deletion-requests and /{request_id}/complete | owner lifecycle review and scoped local purge; inspect exact route before use |
| POST /scans; GET /scans; GET /scans/{scan_id} | fictional simulation only |

Do not silently alter current /posts/.../comments semantics while old consumers exist. Implement new versioned DB-first API, migrate UI, retain live diagnostic route with explicit permission/budget and bounded page.

## Proposed v1 contracts

| Endpoint | Responsibility / permission |
|---|---|
| GET /v1/posts | indexed stored summaries, scoped reader |
| POST /v1/analysis-runs | one Start Analysis action; post_ids, approved budget/monitoring scope, idempotency key; 202 per-post run IDs |
| GET /v1/analysis-runs/{id} | durable run and current batch summary, counts, coverage and actionable state |
| POST /v1/analysis-runs/{id}/pause, /resume, /stop-monitoring | owner/admin, idempotent, budget and authorization checked |
| POST /v1/posts/{id}/sync | operator-only diagnostic reconciliation/history, not normal workflow |
| GET /v1/posts/{id}/comments | DB keyset, limit 50 default/100 max, filters |
| GET /v1/posts/{id}/statistics | cached/precomputed counts, freshness |
| POST /v1/analysis-runs/estimate | cost/coverage estimate; no provider inference or start side effects |
| GET /v1/jobs/{id}; GET /v1/jobs/{id}/events | state/progress, bounded polling or SSE |
| GET /v1/media/{id}/access | scoped short signed read |
| GET /v1/findings; GET /v1/incidents/{id} | indexed review data |
| POST /v1/findings/{id}/review | reviewer decision expected_version |
| GET/POST /v1/cases; GET /v1/cases/{id} | scoped case CRUD |
| POST /v1/cases/{id}/reports | generate draft job |
| GET /v1/reports/{id}/versions/{version} | exact draft/approved artifact |
| POST /v1/reports/{id}/approve | step-up, version/hash/recipient/attachments |
| POST /v1/reports/{id}/deliver | disabled unless supported; approval validation |
| POST /v1/copilot/messages | scoped A5 conversation |
| GET /v1/billing/summary | owner/billing role, real meter |
| POST /v1/webhooks/meta, /telegram, /whatsapp | separate provider-authenticated signed inboxes; Meta challenge GET |

Proposed not shipped. Standard errors code/message/retryable/trace ID (no raw provider messages); 401 unauthenticated, 403 forbidden, 404 scoped resource, 409 conflict/stale version, 422 invalid input, 429 quota, 503 disabled/unavailable. Cursor opaque bounded, filter/sort bound, tenant authorized, chronological null strategy. Use response fields items,next_cursor,has_more,coverage,as_of. Request idempotency keys on expensive writes with scoped payload fingerprint; reject same key/different payload. Use OpenAPI generation and contract tests.

## UI plan

- Posts: select post(s), confirm budget/monitoring scope if needed, press **Start Analysis** once. One durable run per post. Show estimated reported total vs unique observed/current analyzed, progress and initial completion/monitoring state; View Results, Pause/Resume, Stop monitoring and actionable reconnect/budget/retry. No import/save/history/refresh-window/hourly schedule/agent-launch buttons in normal view. A new/edited comment is monitored automatically within approved scope. Advanced diagnostics retains internal ingestion controls with explicit access and honest labels. Before real inference ships, offer a single truthful Prepare comments action if needed; never label ingestion as analysis. See [canonical batch UX](18_UNIFIED_BATCH_WORKFLOW.md).
- Filters/search backend, severity/language/media/status and legitimate criticism; thumbnails lazy loaded, video user-initiated; masked sensitive content, accessible keyboard/focus, Bangla fonts. No full dataset loaded; progress SSE or bounded polling stops terminal/hidden.
- Dashboard: precomputed unique current outcomes by modality/coverage, separate pending/partial/failed, reported total is estimated. Internal queue depth, cursor, stage retries, provider cooldown belong in operator diagnostics; normal user sees plain-language actionable status. Results update after edits; old result marked stale while reanalysis pending. Demo clearly isolated.
- Findings/cases: reviewer triage, dismiss/confirm/context, evidence and author scope, manual profile link verification, report comparison, PDF download, exact approval preview, receipt status.
- Settings: Page connection/reconnect, monitoring/retention, roles, budgets, notifications, verified links, deletion request. Billing shows actual/estimated provider unit/cost per agent, markup, caps and invoices when implemented.
- Landing: honest capability wording, no fictional metrics promoted as real; public legal links retained. Existing design system/theme/motion can remain; respect reduced motion/mobile accessibility. Replace fixtures only with real API, no hardcoded results.

Acceptance: reopen stored post causes zero Meta calls, 50-row page regardless 1M, refresh does not duplicate, progress survives reload, only authorized media, demo explicitly labeled, errors/retry/partial and empty states truthful.

## SS-009 and SS-007 implemented contract (current transitional UI)
GET /ingestion/posts/status?post_ids=UUID&post_ids=UUID (max 25) returns scoped state and latest job, checkpoint/success/error; no raw Graph cursor. GET /ingestion/posts/{id}/comments?limit=50&content_type=all&cursor=... returns newest-first records with NULL dates last, opaque filter/post-bound continuation and has_more. Legacy after_id accepted via scoped anchor lookup; no OFFSET. Media type filter indexed by 0005. Saved reads require active authorized selected Page; disconnected or other Page returns 404. Selecting a real post reads stored records and status, no Graph history request. Explicit Import new selections and confirmed Refresh history queue worker jobs. 50-row page replaced on Next/Previous, max 20 prior cursors, no accumulating million-row list; first page updates on committed checkpoint; active status polls at 3s, terminal polling stops. Advanced live diagnostic is collapsed and one-page-per-action. Media remains temporary provider URLs, not private binary storage. Bounded SS-007 window refresh and optional scheduler are implemented and live window refresh observed. Existing buttons are transitional, not final UX; real webhooks, private media, batch barrier and AI remain pending.

Acceptance addition: 5,302 accessible comments on 54 ideal pages; one Start Analysis request (after cost confirmation), durable progress across reload; no next historical page until terminal batch closure; one simple results screen, no default diagnostics controls. Show failed/partial/reused separately and never count stage tasks as comments. API routes above are proposed, not implemented; SS-051 can simplify preparation before SS-017/018 wire real analysis.

### Transitional simplification (SS-051 partial)
Normal Posts view shows selected posts above the grid, one preparation/update action, plain status, and optional saved comments. Initial/failed historical retrieval uses history; prepared posts use bounded window only if enabled; active/unknown statuses do not enqueue. A mixed selection prepares unfinished posts first. Advanced options retain explicit historical confirmation, window/schedule controls, author metadata and detailed counters; live diagnostic separately collapsed. Real Page no longer offers a primary fictional scan button. No change to backend authorization, existing schedules, or retrieval semantics; no actual Start Analysis until SS-050/017/018. Browser smoke pending.

Current stored media route: GET /media/{id}/content uses same-origin authenticated access and validated single Range; no public presigned URL. Current saved comment page prefers verified private storage. SS-045: bounded page_media lookup for exact current-version occurrence and verified ready asset; saved image/GIF/video use same-origin /media/{id}/content, cookie/workspace/selected Page/current version/retention checks, computed private object key, MIME/size/hash metadata and exact single byte range validation, bounded stream and no public URL. Expired/disabled captured files never silently fall back to Meta; uncaptured records retain labeled transitional provider previews. Synthetic storage and range/tenant tests; actual bucket playback, stored thumbnail derivatives and live browser smoke pending. No schema change.

SS-048 0015: transactional post statistics, current-version run outcomes (including stale), closed-batch counters, bounded selected-post progress polling with provider-reported totals separate from saved unique and observations, synthetic profile excluded. Migration seeds exact existing counts. Row triggers add write contention per hot post/run; verify throughput and migration duration at target scale before production expansion. No SSE needed for current bounded polling. Real result UI remains G3; no inference enabled.

SS-051: selected post cards consume precomputed progress; separate unique saved, available locally, provider reported estimate, current-version real run outcomes and terminal batch progress. No global percent from provider estimate. Read-only real-run UI excludes synthetic profile via API; active/paused owner disables preparation and scheduling controls. Existing diagnostic history/window and stored-page navigation preserved. No fake Start Analysis or writable run controls; authorized real launch, findings and controls remain SS-017/018. Browser smoke still pending.
