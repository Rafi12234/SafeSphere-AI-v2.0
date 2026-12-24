# 06 — Media ingestion, private object storage and lifecycle

## Current versus target

Current parser stores attachment metadata and preview/source/target URLs in social_comments.attachment_metadata; the image/GIF previews work; video streams via same-origin FastAPI endpoint using encrypted 30-minute scoped ticket, bounded 100 MiB and ranges. Signed CDN URLs can expire and each stream can hit Meta. No binary evidence storage, extraction, automatic author avatar capture or permanent media download currently exists.

Target: PostgreSQL stores text/metadata/reference only; private S3-compatible object storage holds permitted image/GIF/video/audio/derived files and reports. Use local MinIO for development or configured provider; production service chosen by cost/region/compliance. No public bucket, no database BLOB/base64, no presigned URL as permanent reference. Adapter methods put_stream, head, get_range, sign_read, delete; provider endpoint/config independent of application.

## Media job contract

1. Ingestion records occurrence and enqueues media-download job transactionally (target SS-044/046/050). Membership references exact comment version and expected media stages. Download/OCR/frames/ASR/vision participate in current historical batch barrier; text-only processing runs independently while media work proceeds. Identify provider type/target, attachment slot, comment version; record exact provider permalink and capture timestamp. Text-only skips media.
2. Check authorized retention/permission and scoped existing asset; reuse only when reliable identity/fingerprint proves same permitted content. If no cached source, fetch fresh provider metadata via gateway only when necessary. Do not attempt bypass of restricted sources.
3. Validate HTTPS approved hosts, port, DNS/private-address protections and each redirect or disallow; no browser-provided arbitrary URL, cookies, token forwarding, proxy abuse. Restrict GIPHY/Tenor direct links decoded from Meta wrappers; no arbitrary external URLs. Timeout/connect/total duration, bounded streaming bytes, MIME sniff/magic, max dimensions/pixels/frames, decompression bombs, malware scan. Sandbox untrusted decode with CPU/memory/disk limits and no network. Do not execute uploaded files.
4. Stream to temporary file/object; compute SHA-256 on retrieved bytes; verify content and size. Put encrypted private object, commit asset and occurrence reference atomically with downstream event; DB/object store not one transaction: idempotent deterministic key, cleanup orphan temporary objects, retry safely after crash. Never label CDN rendition as original upload unless provenance proves it.
5. Extract thumbnail, OCR, frames/audio as separate versioned derivatives; capture coverage and extraction version; enqueue A2 only after required available data. Image/GIF/video have bounded separate pools; terminal unavailable/partial/failure must be persisted and counted without pretending successful analysis. Retry only failed stage; do not block a DB transaction or redo entire page. See [batch contract](18_UNIFIED_BATCH_WORKFLOW.md). Failed or unavailable status explicit; avoid repeated expensive download. Metadata and object TTL governed by policy.

## Object layout (example)

```text
workspaces/<workspace_uuid>/media/<asset_uuid>/source.mp4
workspaces/<workspace_uuid>/media/<asset_uuid>/derived/<version>/poster.webp
workspaces/<workspace_uuid>/media/<asset_uuid>/derived/<version>/frames/...
workspaces/<workspace_uuid>/cases/<case_uuid>/reports/<report_version>/report.pdf
```
Use opaque IDs, not names or provider personal IDs; DB contains keys, sha256, MIME, bytes, source/capture status, width/height/duration, retention deadline, provenance, processor version. Dedup by SHA-256 within workspace/authorization scope and reference counts; preserve occurrence-specific timestamps and context. Reference count deletion must be transactionally safe; no global cross-tenant dedup or identity correlation. Source URLs treated as short-lived sensitive data, never log.

## Media type routing

| Type | Stored asset | Derived data |
|---|---|---|
| Text | original text in PG | normalized text, language |
| Image/sticker | available JPEG/PNG/WebP | thumbnail, Bengali/English OCR, vision |
| GIF | actual full animation if accessible | ordered timed frames, OCR, visual sequence |
| Video | available MP4/WebM etc | probe metadata, sampled frames, audio, timestamped transcript, OCR |
| Mixed | all accessible modalities | fuse A1/A2 results with context |
| Unavailable | metadata and reason only | partial/unknown, no fake analysis |

Default analysis sampling in [AI execution](07_AI_EXECUTION.md). Playback read: check workspace and asset authorization; issue short signed object read or private authorized range proxy. Do not fetch provider repeatedly for saved media. Lazy thumbnails, load video on intent, range seek. Streaming fallback for permitted live data until object storage verified. Signed URLs should expire promptly; account revocation limits future access, existing link exposure bounded by TTL.

## Retention and capacity

Do not assume permitted API read authorizes indefinite retention or external AI transfer. Separate transient download, routine monitoring, necessary case evidence and derived results; retention/deletion policy with owner/legal/provider review before activation. Delete orphan files, objects, derivatives, search/cache and related model data where required; backup expiry and exceptions documented. Legal hold only if lawful and provider-compliant. No raw video sent to every model; minimize and control retention of frames/transcripts.

Illustrative 1M comments: 2 KiB each structured ~2.05 GB decimal before indexes; 8% images at 0.5 MB = 40 GB; 3% GIF at 2 MB = 60 GB; 1% video at 5 MB = 50 GB; ~150 GB binary before dedup/derivatives/replication/egress. Measure actual media distribution, compression, retention and costs. Proposed initial cap 100 MiB/video aligned with current player, plus bounded duration/frames; decide policy by plan. Larger allowed assets can be processed separately with explicit quotas.

## SS-044 implemented capture foundation
SS-044 0012: exact current comment-version media occurrence in existing comment_media, scoped content-addressed media_assets, derivative schema, transactional enqueue on persistence and existing-current metadata seed. Dedicated optional python -m app.media_worker, explicit private S3-compatible settings and per-connection retention requirement. CDN HTTPS allowlist, DNS public address pinning/TLS, no redirects, bounded streamed bytes/time, container MIME magic, SHA256 and MD5 upload integrity, conditional immutable upload and verified HEAD, tracked reservations, version/lease/credential fence, scoped dedup, retry/unavailable status, disconnect cancellation. Changed source fingerprint can requeue unavailable current occurrences; no stale version uses newer URL. No external storage provisioned or activated, no real binary transfer, no actual extraction/malware decoder or automatic orphan deletion; privacy purge refuses reserved/ready assets pending coordinated storage deletion, explicit retention/cleanup and provider compatibility checks. Tests use synthetic bytes and mocked S3; SS-045 secure playback next.
Configure MEDIA_STORAGE_ENABLED only after verifying private encrypted bucket, least-privilege credentials, approved retention and real permitted sample; do not publish bucket URLs. Run media worker separately, not in API or ingestion loop. Existing temporary preview remains transitional until SS-045. Review reserved/unreferenced asset rows before deletion; never delete shared hash while any occurrence/evidence needs it.

## SS-045 stored playback
SS-045: bounded page_media lookup for exact current-version occurrence and verified ready asset; saved image/GIF/video use same-origin /media/{id}/content, cookie/workspace/selected Page/current version/retention checks, computed private object key, MIME/size/hash metadata and exact single byte range validation, bounded stream and no public URL. Expired/disabled captured files never silently fall back to Meta; uncaptured records retain labeled transitional provider previews. Synthetic storage and range/tenant tests; actual bucket playback, stored thumbnail derivatives and live browser smoke pending. No schema change.

## SS-044/045 isolated protocol integration
The private-storage workflow runs an isolated PostgreSQL 16 plus local pinned Silo (S3-compatible) stack and exercises the real S3 adapter, conditional content-addressed upload, exact-version worker capture, scoped deduplication, same-origin GET and byte ranges, anonymous bucket denial, cross-workspace denial, metadata mismatch and expired/revoked playback. Test inputs are synthetic; no external CDN, real Meta, production database or object storage is used. This is protocol-level verification, not browser decoding or proof of production provider compatibility. GitHub Actions run 48774641538 passed at 7dcbc99b2c48c2001aeb04895f4cd9c114664494 after fixing the order-dependent Cache-Control assertion; both private and no-store remain required. Standard CI also passed (48774641526). Production activation, approved retention/cleanup, derivatives and live browser smoke remain gates.

## SS-045 browser decoding validation
The isolated S3 workflow now additionally starts an ephemeral loopback Uvicorn HTTP server and exercises Chromium against the authenticated private-media endpoint using locally generated PNG, two-frame GIF and VP8 WebM fixtures. Checks real image/GIF decode, video metadata and playback progress, and a separate authorized-but-unrelated workspace denied the same URLs. The browser fixture is not the full Next.js UI, real Meta media, or a production storage provider. Browser CI result must be verified before promoting this gate.

## SS-044 scoped retirement (0017)
The retention review endpoint is read-only, owner-only and pages at most 100 exact scoped assets without returning object keys. Review reasons distinguish policy not set, live/in-flight shared occurrence, evidence/derivative/analysis dependency, retention not elapsed and operator review. A review is not approval. Before any live erasure, verify legal/provider retention policy, backup and storage version/hold behavior, review migration and obtain owner/domain approval. The optional exact-asset operator command requires MEDIA_CLEANUP_ENABLED=true, configured private storage and explicit confirmation. It rechecks scope/dependencies, marks occurrences expired and the generation retiring transactionally, then verifies object metadata and conditionally deletes only its key outside SQL locks. Versioned/suspended or mismatched objects fail closed. Existing legacy keys remain readable; new generations include asset UUID, so delayed writes cannot destroy a newly captured generation. Retired tombstones remain for repeated absence reconciliation (due again after 24h), not automatically scheduled; the operator can invoke a bounded --scan page (max 25 assets) per approved connection and resume using the returned cursor. No provider-side deletion, backup erasure, legal-hold override or production activation. The local comment purge still refuses dependent asset rows pending comprehensive privacy operator review. Never remove tombstones or run an old capture worker against the new schema. Future evidence/AI writers must honor the retirement state. No production SQL run in this PR.
