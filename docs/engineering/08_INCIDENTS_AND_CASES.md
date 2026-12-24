# 08 — A3 incident intelligence and human case workflow

A3 consumes versioned A1/A2 findings, not a million raw comments. It incrementally aggregates authorized Page/thread/time windows; database does deterministic counting/grouping, selected contextual model assesses bounded evidence. Current incidents/incident_findings tables are tied to simulated scans; inspect FK/unique constraints before extending continuous mode.

## Grouping strategy

- Use stable provider author ID mapped to local author record only within authorized workspace+connection scope. Missing ID = unknown, not another account; do not link by display name, face, writing style or assumed public ID. No cross-customer dossiers.
- Candidate groups by author + Page + time window + category, post/thread + target, content pattern (asset hash as content similarity, not identity). Multiple authors with similar wording may be coordinated or coincidence: label uncertain, require review. Do not treat public criticism volume as abuse.
- Maintain incremental group summaries, counts distinct comments, first/last observed timestamps, unique posts, severity and confidence/coverage. Use indexed queries and deterministic rules; avoid entire comment corpus in prompt. Contextual A3 reviews bounded representative evidence plus contradictory context; preserve all relevant IDs.
- Incident output includes scope, type, finding IDs/version, chronology, observed pattern vs inference, severity rationale, alternative explanations, partial coverage, reviewer status. Severity not guilt or legal conclusion. High severity/credible potential threat escalates human review promptly; no autonomous policing.

## Lifecycle

candidate → triage → under_review → confirmed/dismissed/needs_context → resolved/reopened. Idempotency key based on scope and deterministic group/window/version; human corrections retained, subsequent edits/deletion flag stale findings. Incident aggregation events/outbox after new/changed finding, no repeated model call on unchanged group. Distinct human-reviewed actions with actor/time/reason and optimistic expected version.

Case opening is a reviewer action selecting relevant comments/media/incident. Evidence captures actual records and original permalinks, not inferred author identity. Case may have multiple versions, comments, reviewer notes and limited access. A4 gets selected reviewed facts, not arbitrary tenant corpus. Link original comments even if no profile URL; user may manually verify profile with provenance/time and scoped ID association. Authorities determine real identity if appropriate. Test content never submitted.

Acceptance: same known scoped ID across posts grouped; different IDs same name separate; unknown remains unknown; edits invalidate group; repeated duplicate delivery not duplicate incident; real and demo never mix; review correction persisted; cross-tenant access blocked; high-risk candidate surfaced quickly with evidence and uncertainty.

Unified workflow: A3 consumes committed current-version fused results asynchronously; it is not part of the per-page historical barrier. Edits mark old findings stale and update group projection only from matching current version. A superseded historical result may remain permitted audit evidence but must not inflate current counts. See [batch contract](18_UNIFIED_BATCH_WORKFLOW.md).


SS-020 0022: asynchronous real incident projection with scoped stable-provider-author/category/week grouping, unknown/uncertain comments isolated, unique current member per comment and incremental count/version/reopen updates. Exact latest real result/fusion receipt, bounded queue and periodic context/retention recheck, evidence revalidated on read. Owner/admin optimistic review transitions with actor/reason history. No inferred identity or legal verdict; no additional paid contextual A3 model. No production migration or activation. CI pending.

#50 merged eed1cb7f4c96299f1755cf1d8962533a934e8ef7 (CI 48969960669, storage 48969960697); #51 merged 9eb2f72cb011f040eff720c03e499bd700d32da8 (CI 48970122255, storage 48970122211; 160 backend, 10 frontend). No production activation.


SS-021: real Cases screen uses selected authorized Page and bounded incident/evidence pages, original current-version comment text and same-origin retained media only, optimistic reviewer transitions and correction reasons. No fictional client-generated cases for a real Page, no external action; demo scans separate. CI pending.
