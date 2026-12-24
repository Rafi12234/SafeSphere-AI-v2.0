# 01 — Product vision, scope and success

## Mission

SafeSphere AI is a Bangladesh-first, multilingual creator-safety platform. It helps authorized Facebook Page owners monitor comments, distinguish legitimate criticism from potentially harmful conduct, identify contextual patterns, preserve permitted evidence and prepare human-reviewed complaints. It is a hackathon prototype first and a future multi-tenant SaaS second.

**Current scope:** team-owned Trufelora Page and consenting testers; real text, image, animated GIF and video comment access verified in that controlled environment. Public Meta App Review/business verification is deferred, not bypassed. No personal timeline, private messages, scraping, arbitrary public-figure Pages or global tracking of individuals. A public figure can use the future product only for a Page they are authorized to connect. Meta may withhold names, IDs, media and comments; never promise completeness or real-world identity.

## Users and permissions

| Actor | Intended access |
|---|---|
| Visitor | Public landing and legal pages only |
| Owner | Manage workspace, Pages, budgets, retention, final approval |
| Admin | Manage authorized Pages, sync and analyses; delegated permissions only |
| Analyst/reviewer | Assigned findings/cases, annotation, draft revisions; no unchecked delivery |
| Read-only member | Authorized summaries and permitted content |
| Workers | Scoped service identities, least-privilege access; no arbitrary tools |
| Linked chat user | Verified account, minimal notifications, web step-up for approval |
| Platform operator | Audited operational access, no blanket tenant-data access |

Existing membership implementation is narrower than target RBAC; implement and test permissions explicitly.

## Full intended journey

1. Register/login; create workspace, configure privacy, consent and spend limits.
2. Connect eligible managed Page through official Meta OAuth. Select posts from stored post summaries; press Start Analysis once after required budget/retention confirmation.
3. For each post fetch up to 100 accessible comments, persist versions and classify into text/image/GIF/video/mixed; A1 and A2 modality pipelines run concurrently within that batch. Persist individual results and coverage. Only when all members reach terminal outcomes fetch the next historical page. See [unified batch contract](18_UNIFIED_BATCH_WORKFLOW.md).
4. Automatically monitor new/edited comments via verified webhooks and bounded reconciliation fallback; reanalyze changed versions and update current results without duplicates or stale overwrites. Show simple progress, results, pause/resume/stop and actionable errors. Dashboard reads saved data; technical sync controls are advanced diagnostics. No real analysis label until inference is implemented.
5. A3 groups relevant findings by authorized Page, thread, time and reliable author ID. Human reviews uncertain/serious results, dismisses false positives and creates evidence cases.
6. A4 prepares factual report, evidence manifest and PDF with verified Bangladesh legal citations retrieved via Policy MCP.
7. A5 answers grounded questions and helps revise drafts via dashboard, Telegram and WhatsApp. No raw private data in unsolicited chats.
8. Owner approves exact immutable report version, destination and attachments after strong authentication. Supported official delivery only after approval; otherwise export for manual submission. Show delivery receipt separately from official acceptance.
9. Meter actual eligible provider costs, 30% markup, quotas, refunds and retention/deletion.

## Product commitments

- 500K–1M accessible comments per post is the design target; 10M synthetic aggregate initial test. Not a guaranteed Meta capability, tested throughput or SLA.
- Fast database-first experience independent of Meta response time; bounded background sync and analysis; partial coverage visible.
- Bangla, Banglish, English, mixed scripts; protect political speech, satire, criticism and counterspeech. No guilt verdicts or automatic irreversible moderation.
- Minimize personal data. Do not infer identity from names, photos, writing style or missing IDs. Scoped IDs are not universal Facebook profile IDs.
- Save permitted content and valid findings once; refresh changes, reanalyze on version/context/policy change. Respect provider terms and deletion.
- Portable PostgreSQL and S3-compatible storage; no mandatory Kafka, Kubernetes or sharding initially.
- Real private demo, genuine inference and human approval. Fictional demo data stays isolated and never enters genuine evidence.
- Future public release separately gated by provider approvals, privacy/legal review, security, usage economics, load tests and operations.

## Five logical agents

A1 Text Safety; A2 Visual Safety; A3 Incident Intelligence; A4 Evidence and Report Writer; A5 Safety Copilot. These are bounded logical roles backed by workflows and model pools, not five autonomous agents independently calling Meta or processing every comment.
