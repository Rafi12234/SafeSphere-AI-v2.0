# Cloudinary private storage activation (SS-044 extension)

Use a dedicated Cloudinary product environment. Review terms, data processing/retention, regional requirements, access control and free-plan limits for authorized Page media and reports before storing real content. Do not enable anonymous access, unsigned presets, transformations, eager processing, AI add-ons or public sharing. Review default signed upload presets and disable backups for this environment; uploads specify authenticated delivery, no overwrite and backup=false. Server-only credentials.

In backend/.env:
MEDIA_STORAGE_PROVIDER=cloudinary
MEDIA_STORAGE_ENABLED=true
CLOUDINARY_CLOUD_NAME=actual cloud name
CLOUDINARY_API_KEY=actual API key
CLOUDINARY_API_SECRET=actual API secret
CLOUDINARY_ERASURE_APPROVED=false

Existing S3 settings are ignored by Cloudinary. The default provider remains s3. No new dependency or database migration is required for the adapter. All services must select the same provider/account. Existing S3 keys remain readable using S3, and new Cloudinary keys contain an account fingerprint and the existing workspace/connection/generation path. Changing providers or cloud names with existing assets is not a migration: reads and dedup conflicts fail closed. Do not rewrite keys or delete existing assets to switch. Review and migrate existing assets separately.

Images and GIF use image, MP4/WebM video use video, PDF uses raw. Original SHA-256 and size are verified before upload and again via authenticated asset-ID original download after upload/reuse and before any read. No public delivery URLs are returned or persisted. Existing authenticated media/evidence/report endpoints continue serving files from backend. Range reads verify the whole original in a temporary file before returning the selected bytes; this costs extra bandwidth and is not a streaming optimization. Cloudinary-specific conservative caps: 10,000,000 bytes image/GIF/PDF, 100,000,000 bytes video; actual plan limits may be smaller. Admin API quotas and storage/bandwidth credits apply; no automatic retry or public fallback inside the adapter. If downloads are blocked by free-plan PDF delivery security settings, review account settings and verify private delivery before enabling reports.

First use generated JPEG/GIF/MP4/PDF test fixtures on a dedicated account; verify unsigned original/derived delivery is denied, exact bytes match, no URLs/keys appear in responses/logs, range playback and quota handling. CI uses mocked Cloudinary HTTP; existing S3 integration runs unchanged. Actual Cloudinary account, plan and network behavior still need verification. Keep MEDIA_CLEANUP_ENABLED=false and CLOUDINARY_ERASURE_APPROVED=false until reviewed lifecycle and backup/CDN erasure tests pass. The existing retirement workflow checks scoped references first, then adapter verifies metadata and bytes, destroys by immutable asset ID and checks absence; unknown/ambiguous deletion requires manual review. No claim of verified backup erasure.

Requires existing schema upgrade through 0037, reviewed Page retention, private capture worker and same provider configuration on API and workers. No production credentials, cloud uploads, deletion or database modifications in this PR. References: https://cloudinary.com/documentation/control_access_to_media ; https://cloudinary.com/documentation/image_upload_api_reference ; https://cloudinary.com/documentation/admin_api ; https://cloudinary.com/pricing/compare-plans .
