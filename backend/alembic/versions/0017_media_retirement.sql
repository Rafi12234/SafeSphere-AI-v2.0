-- SS-044: immutable object generations and durable retirement tombstones.
-- Existing keys and asset/occurrence references are preserved.
ALTER TABLE media_assets DROP CONSTRAINT media_assets_status_check;
ALTER TABLE media_assets DROP CONSTRAINT media_assets_workspace_id_connection_id_sha256_hex_key;
ALTER TABLE media_assets
 ADD CONSTRAINT ck_media_asset_status CHECK(status IN ('reserved','ready','retiring','retired')),
 ADD COLUMN cleanup_due_at timestamptz,
 ADD COLUMN cleanup_lease_owner text,
 ADD COLUMN cleanup_lease_until timestamptz,
 ADD COLUMN cleanup_attempts integer NOT NULL DEFAULT 0 CHECK(cleanup_attempts>=0),
 ADD COLUMN cleanup_verified_at timestamptz,
 ADD COLUMN cleanup_error text,
 ADD CONSTRAINT ck_media_cleanup_lease CHECK((cleanup_lease_owner IS NULL)=(cleanup_lease_until IS NULL));
CREATE UNIQUE INDEX uq_media_assets_active_hash
 ON media_assets(workspace_id,connection_id,sha256_hex) WHERE status IN ('reserved','ready');
CREATE INDEX ix_media_assets_retention_scope ON media_assets(workspace_id,connection_id,id);
ALTER TABLE comment_media DROP CONSTRAINT comment_media_capture_status_check;
ALTER TABLE comment_media ADD CONSTRAINT ck_media_capture_status
 CHECK(capture_status IN ('legacy','pending','running','retry','ready','unavailable','failed','cancelled','expired'));

-- Lock a live generation before creating new direct references. Retirement
-- locks the same asset FOR UPDATE and rechecks all existing dependencies.
-- A retired object cannot be attached to new media, derivatives or evidence.
CREATE FUNCTION safesphere_guard_media_asset_reference() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE asset_status text;
BEGIN
 IF NEW.asset_id IS NULL THEN RETURN NEW; END IF;
 SELECT status INTO asset_status FROM media_assets
 WHERE id=NEW.asset_id AND workspace_id=NEW.workspace_id AND connection_id=NEW.connection_id
 FOR SHARE;
 IF asset_status IS NULL OR asset_status NOT IN ('reserved','ready') THEN
   RAISE EXCEPTION 'Media asset generation unavailable' USING ERRCODE='23514';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER guard_comment_media_asset_reference BEFORE INSERT OR UPDATE OF asset_id
 ON comment_media FOR EACH ROW EXECUTE FUNCTION safesphere_guard_media_asset_reference();
CREATE TRIGGER guard_media_derivative_asset_reference BEFORE INSERT OR UPDATE OF asset_id
 ON media_derivatives FOR EACH ROW EXECUTE FUNCTION safesphere_guard_media_asset_reference();

CREATE FUNCTION safesphere_guard_evidence_media_reference() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE asset_record record;
BEGIN
 FOR asset_record IN
   SELECT a.workspace_id,a.status FROM media_assets a
   WHERE a.storage_key=NEW.storage_key OR EXISTS(
     SELECT 1 FROM comment_media m WHERE m.id=NEW.media_id AND m.asset_id=a.id)
   ORDER BY a.id FOR SHARE OF a
 LOOP
   IF asset_record.workspace_id<>NEW.workspace_id OR asset_record.status<>'ready' THEN
     RAISE EXCEPTION 'Evidence media generation unavailable' USING ERRCODE='23514';
   END IF;
 END LOOP;
 RETURN NEW;
END $$;
CREATE TRIGGER guard_evidence_media_reference BEFORE INSERT OR UPDATE OF media_id,storage_key
 ON evidence_items FOR EACH ROW EXECUTE FUNCTION safesphere_guard_evidence_media_reference();

CREATE FUNCTION safesphere_guard_report_media_reference() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE asset_record record;
BEGIN
 SELECT workspace_id,status INTO asset_record FROM media_assets
 WHERE storage_key=NEW.document_storage_key FOR SHARE;
 IF FOUND AND (asset_record.workspace_id<>NEW.workspace_id OR asset_record.status<>'ready') THEN
   RAISE EXCEPTION 'Report media generation unavailable' USING ERRCODE='23514';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER guard_report_media_reference BEFORE INSERT OR UPDATE OF document_storage_key
 ON report_versions FOR EACH ROW EXECUTE FUNCTION safesphere_guard_report_media_reference();
