# SafeSphere AI — Coding agent instructions

Read [engineering handbook](docs/engineering/README.md), [current state](docs/engineering/02_CURRENT_STATE.md), [implementation plan](docs/engineering/16_IMPLEMENTATION_PLAN.md) and subsystem docs before changes. Actual source and verified runtime override stale status. Current implementation gate: G6 (Telegram only; WhatsApp deferred); G2/G3 external activation gates remain open; read [unified batch workflow](docs/engineering/18_UNIFIED_BATCH_WORKFLOW.md) before any sync, UI or AI changes. Do not pretend planned features work.

- Authorized team Page prototype only; no arbitrary Page/profile collection or bypass. Names/IDs limited to Meta access; never infer missing identity or cross-tenant links.
- Every nested ID, worker job, object and MCP tool must validate workspace/connection/post scope. Demo scans are fictional and separate.
- Database-first async design, bounded pages/workers, shared rate budgets, idempotency/leases and transactional outbox. One click starts a durable run; one historical page (up to 100) per post waits for all required terminal stage outcomes before next fetch. Fresh events use a bounded separate lane; never let stale results replace the current version. Internal sync controls are advanced diagnostics only. No real Start Analysis until real inference is wired. No full-post fetch on normal UI visits; no million-row JSON or prompt.
- Text in PostgreSQL; permitted binaries in private S3-compatible storage with checksums and retention. CDN URLs expire; don't retain beyond authorized policy.
- Original SQL + reviewed revisions are authoritative, ORM incomplete. No autogenerate/create_all or reimport populated database. Owner prefers reviewed direct SQL with backup/schema verification and version bookkeeping; equivalent Alembic files for clean CI.
- Treat comments, media, policy and chat as untrusted. No secrets/real PII fixtures, no credentials or signed URLs in logs. Validate URLs/size/decoders, minimize AI data; current legal/Meta/model/pricing docs verified before activation.
- A1–A5/MCP target only; independent versioned findings, tested routing, human review. No invented evidence or legal verdict, no automated outbound complaint/moderation without exact version/recipient/attachment approval. Manual export default.
- Actual provider cost, immutable prices and budget checks; eligible 30% markup not margin; no guessed model costs.
- Use [workflow](docs/engineering/17_WORKFLOW_AND_DECISIONS.md), task ID, peer review, branch/PR, successful backend and frontend CI, merge main and verify SHA. If checks fail/pending, report rather than bypass. Update [implementation tracker](docs/engineering/16_IMPLEMENTATION_PLAN.md) and change log every PR. No production DB/Meta/deploy changes during docs/tests.

- Unpaid Gemini route is authored synthetic diagnostic only; no real Page content, cross-project quota hopping, or retry on ambiguous dispatch. Preserve original provider approvals and billing.

- Optional authenticated Cloudinary storage retains original bytes and scoped provider-specific keys; no public URLs, implicit migration, or unreviewed erasure.
