# 11 — Three MCP servers, A5 and messaging

Target only. MCP is typed tool interface over existing authorized services; not data store, queue, or per-comment model loop. Start logical servers in same codebase, split deployments only if justified. No unrestricted SQL, arbitrary network fetch, raw credentials, unrestricted report delivery or tool access. Service identity and actor/workspace propagated by trusted gateway, never from free text. Validate input/output schemas, bounded pages/time, budget, tool audit, redact errors. User comments/documents/messages may contain injection; tool responses are data. Mutations require RBAC and optimistic version; high-risk actions via deterministic UI approval, not an agent.

| Server | Proposed tools |
|---|---|
| Social MCP | list_pages, list_posts, list_comments (stored), get_ingestion_job, get_analysis_run, request_analysis (queued, budgeted owner/admin; internal request_sync diagnostics only) |
| Safety & Evidence MCP | get_scan_summary, search_findings, get_incident, get_case, propose_case_update, create_report_draft, get_report_version |
| Policy MCP | search, get_official_source, verify_citations |

Tool envelope actor/workspace from auth, trace ID, request ID, operation, version, limit/cursor, result with provenance and errors; caller cannot supply trusted scope. Read-only default; draft-only case/report changes audited. Test injection, unknown tools/IDs, tenant boundaries, rate/limits and revoked connections.

## A5 Safety Copilot

Answers questions about authorized stored comments, findings, incidents, evidence, policy sources and progress via scoped tools; uses bounded query/retrieval, not full corpus. Explains uncertainty, coverage, costs and next action. Can propose revisions and request the same scoped one-click analysis/monitoring run through role and budget checks, not expose routine sync controls or bypass its barrier; cannot approve/send. Link evidence/citations; never guess identity or legal outcome. User feedback becomes versioned draft and review, not hidden prompt edits. Conversation memory scoped, retention/minimization, no cross-tenant sharing.

## Telegram

Verified account linking via short-lived one-use web token; bind provider chat/user to SafeSphere user+workspace, revoke/unlink. Personal chats default, no groups or forwarded-token access. Verify webhook secret header per provider, durable inbox dedup update_id, ACK quickly, worker handles bounded intents. Commands/status/cases/report/revise/help/unlink and conversational equivalents. Minimal notification and short authenticated deep link; do not send raw sensitive evidence to unsolicited chat. Step-up web approval exact report package; no chat-only "yes" as final authorization. Handle retries, provider receipts, opt-out, limits, compromised bot rotation.

## WhatsApp — deferred by owner (G5 Telegram-only)

Future optional integration; no WhatsApp implementation or credentials required for current G5. Same MessagingAdapter and case/review state. Use approved WhatsApp Business Platform/Cloud API, verified phone/identity linking, webhook verification, template approval, opt-in/out, current message window and pricing rules verified at implementation. External approval separate from Facebook Page permission. Unknown contact denied, expired link rejected, failed message visible; no unsupported automation. Both transports can review feedback and request new version; dashboard remains usable when provider down. Log only minimal metadata; price actual provider charge once. Acceptance: link/unlink, forged/replayed events denied, other workspace cannot read, revision creates new version, explicit web approval required, provider failures finite.

SS-028 first slice: in-process three typed read-only logical servers, authenticated internal gateway, bounded stored reads, exact report/citation verification, per-workspace tool rate and metadata audit. No unrestricted external MCP/OAuth transport; mutation tools follow through the existing authorized run and report services. No external delivery.

SS-029 first slice: local and approved paid A5 reference selection turns with explicit topic, bounded tool context, independent metering and a private UI. No unbounded chat memory or external sending. Paid model returns only reference indices and review-focus codes; local mode is clearly not a model call. Revision proposals and natural routing remain to be completed. CI pending.

SS-030: two-step pairing uses Telegram deep link plus independent code in signed-in Settings; provider secret header, private non-forwarded updates, durable inbox/outbox, explicit feedback and opt-in minimal notices. No approval command or sensitive evidence in chat. Telegram Bot API references: https://core.telegram.org/bots/api and https://core.telegram.org/bots/features. Live webhook activation pending; report-specific feedback handoff follows SS-032.

SS-032: bounded version-specific review threads accept web notes, selected verified Telegram feedback and ready exact-report A5 focus. Human edits and confirms the proposal hash, then existing A4 worker creates a new immutable report version. Explicit web-only MCP action endpoint delegates analysis and draft creation to existing authorization and budget services. No approval or send tool. CI pending.
