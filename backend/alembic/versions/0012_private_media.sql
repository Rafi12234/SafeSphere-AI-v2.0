-- SS-044: reuse existing occurrence table; no binary in PostgreSQL.
CREATE TABLE media_assets (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 workspace_id uuid NOT NULL,
 connection_id uuid NOT NULL,
 sha256_hex text NOT NULL CHECK(sha256_hex ~ '^[0-9a-f]{64}$'),
 storage_key text NOT NULL UNIQUE,
 mime_type text NOT NULL,
 file_size_bytes bigint NOT NULL CHECK(file_size_bytes BETWEEN 1 AND 104857600),
 status text NOT NULL DEFAULT 'reserved' CHECK(status IN ('reserved','ready')),
 created_at timestamptz NOT NULL DEFAULT now(),
 ready_at timestamptz,
 UNIQUE(workspace_id,connection_id,sha256_hex),
 UNIQUE(id,workspace_id,connection_id),
 FOREIGN KEY(connection_id,workspace_id) REFERENCES social_connections(id,workspace_id) ON DELETE CASCADE
);
ALTER TABLE comment_media
 ADD COLUMN connection_id uuid,
 ADD COLUMN post_id uuid,
 ADD COLUMN content_version bigint,
 ADD COLUMN asset_id uuid,
 ADD COLUMN capture_status text NOT NULL DEFAULT 'legacy' CHECK(capture_status IN ('legacy','pending','running','retry','ready','unavailable','failed','cancelled')),
 ADD COLUMN capture_attempts integer NOT NULL DEFAULT 0 CHECK(capture_attempts>=0),
 ADD COLUMN capture_due_at timestamptz NOT NULL DEFAULT now(),
 ADD COLUMN capture_lease_until timestamptz,
 ADD COLUMN capture_lease_owner text,
 ADD COLUMN capture_error text,
 ADD COLUMN source_fingerprint text CHECK(source_fingerprint IS NULL OR length(source_fingerprint)=64),
 ADD CONSTRAINT ck_media_version_scope CHECK((content_version IS NULL AND connection_id IS NULL AND post_id IS NULL AND asset_id IS NULL AND capture_status='legacy')
 OR (content_version>0 AND connection_id IS NOT NULL AND post_id IS NOT NULL AND NOT is_demo AND capture_status<>'legacy')),
 ADD CONSTRAINT fk_media_exact_version FOREIGN KEY(comment_id,content_version,workspace_id,connection_id,post_id)
 REFERENCES comment_versions(comment_id,version,workspace_id,connection_id,post_id) ON DELETE CASCADE,
 ADD CONSTRAINT fk_media_scoped_asset FOREIGN KEY(asset_id,workspace_id,connection_id)
 REFERENCES media_assets(id,workspace_id,connection_id),
 ADD CONSTRAINT ck_media_ready_asset CHECK(capture_status<>'ready' OR (asset_id IS NOT NULL AND storage_key IS NOT NULL AND sha256_hex IS NOT NULL AND captured_at IS NOT NULL));
CREATE UNIQUE INDEX uq_comment_media_version ON comment_media(comment_id,content_version) WHERE content_version IS NOT NULL;
CREATE INDEX ix_media_capture_due ON comment_media(capture_due_at,id) WHERE capture_status IN ('pending','retry','running');
CREATE INDEX ix_media_asset_scope ON comment_media(asset_id) WHERE asset_id IS NOT NULL;
CREATE TABLE media_derivatives (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 asset_id uuid NOT NULL,
 workspace_id uuid NOT NULL,
 connection_id uuid NOT NULL,
 kind text NOT NULL CHECK(kind IN ('thumbnail','frames','audio','ocr','transcript')),
 processor_version text NOT NULL,
 parameters_hash text NOT NULL CHECK(length(parameters_hash)=64),
 storage_key text NOT NULL UNIQUE,
 sha256_hex text NOT NULL CHECK(sha256_hex ~ '^[0-9a-f]{64}$'),
 file_size_bytes bigint NOT NULL CHECK(file_size_bytes>=0),
 created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(asset_id,kind,processor_version,parameters_hash),
 FOREIGN KEY(asset_id,workspace_id,connection_id) REFERENCES media_assets(id,workspace_id,connection_id) ON DELETE CASCADE
);
-- Seed only current real, versioned known attachments. No external access.
INSERT INTO comment_media(workspace_id,connection_id,post_id,comment_id,content_version,media_type,capture_status)
SELECT workspace_id,connection_id,post_id,id,current_version,attachment_metadata->>'media_type','pending'
FROM social_comments
WHERE NOT is_demo AND current_version>0 AND attachment_metadata->>'media_type' IN ('image','gif','video')
ON CONFLICT(comment_id,content_version) WHERE content_version IS NOT NULL DO NOTHING;
