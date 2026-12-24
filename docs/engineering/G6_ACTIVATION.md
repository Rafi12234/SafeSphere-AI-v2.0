# G6 activation and release evidence

Status: implementation PRs and isolated tests are not a private/public release decision. No paid model request, production schema migration, external delivery, or provider approval is performed by CI.

## Activation order (owner/operator only)
1. Back up PostgreSQL and private object storage together; record schema and integrity inventory, rehearse restore in an isolated environment. Apply reviewed SQL/Alembic 0034–0036 only after checking prior 0033 and historical receipt uniqueness. Do not reimport the baseline schema.
2. Complete G3/G4/G5 activation guides. Use server-only credentials and reviewed model UUIDs, prices, transfer and quality approvals. AI_PUBLIC_LAUNCH_ENABLED is the legacy name of the authenticated real-analysis UI launch flag; it is not Meta public SaaS approval.
3. BILLING_ENABLED enables owner-only review. Never charge or claim tax invoice readiness; current amounts are metered AI calls only. No payment gateway.
4. OPS_ENABLED with OPS_METRICS_TOKEN (independent random secret, private HTTPS header only), worker flags and separate python -m app.ops. Review alert codes, threshold and stale heartbeat measurements. SECURITY_HARDENING_ENABLED with shared auth caps, edge protections and operator cleanup.
5. Run disposable test suite and 100K/500K/1M per-post benchmark, integrated mock-provider/private storage and aggregate smoke; in GitHub Actions select SafeSphere aggregate scale, Run workflow, main, full=true for 10M. Verify actual result artifact, capacity and threshold misses. No 10M pass implied by smoke.
6. Manually verify actual authorized Page, Bengali/English text, image, GIF/video, A3, reviewed policy/A4, A5, Telegram pairing/feedback, exact new report version, password-bound manual export, billing, privacy/disconnect, accessible keyboard/mobile flow. No automatic official complaint sending.

## SS-040 — external public Meta gate
Keep private authorized team Page only. Independently verify current Meta permissions/business verification, App Review, privacy/data handling and unrelated eligible Page authorization. Obtain actual approval evidence; no mock approval, fake screenshots or bypass. The private prototype is not public release permission.

## SS-041 — separate private and public evidence bundles
Run from backend: python -m app.release_check --channel private --commit EXACT_SHA --manifest /private/review.json --artifact-root /private/review-artifacts --check-env
Use public only for distinct public review. The command verifies exact commit, reviewer role/date, local artifact SHA-256 and optional read-only configuration/schema checks. It cannot authenticate the reviewer or external approval, grant release permission, deploy, or infer legal compliance. Do not store actual sensitive records or credentials in GitHub. The template in this directory is deliberately pending. Private and public signoff require owner and appropriate domain reviewer decision after inspecting artifacts. Public additionally needs Meta, unrelated Page, terms, tax/payment, security and SLO evidence. WhatsApp deferred, automated official delivery unavailable; manual export only. Production coordinated restore, provider and backup erasure and legal/privacy signoff remain required.

Rollback: disable feature flags and stop affected workers; do not reverse immutable financial/evidence records or silently release ambiguous holds. Use reviewed forward migrations or coordinated restore with explicit authorization.

For optional local inference, apply the additional reviewed 0037_local_provider migration after 0036; preflight and release checker expect the latest head. No approvals are seeded.
