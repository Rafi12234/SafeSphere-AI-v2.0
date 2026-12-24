-- SS-022 real cases extend the existing authoritative tables; legacy rows remain separate.
ALTER TABLE evidence_cases ADD COLUMN connection_id uuid,
 ADD COLUMN real_group_id uuid, ADD COLUMN group_review_version bigint,
 ADD COLUMN revision bigint NOT NULL DEFAULT 1 CHECK(revision>0),
 ADD COLUMN request_id uuid, ADD COLUMN request_hash text,
 ADD CONSTRAINT uq_evidence_case_real_scope UNIQUE(id,workspace_id,connection_id),
 ADD FOREIGN KEY(real_group_id,workspace_id,connection_id) REFERENCES ai_incident_groups(id,workspace_id,connection_id),
 ADD CHECK(connection_id IS NULL OR (real_group_id IS NOT NULL AND group_review_version>0
 AND request_id IS NOT NULL AND request_hash ~ '^[0-9a-f]{64}$' AND incident_id IS NULL));
CREATE UNIQUE INDEX uq_real_case_request ON evidence_cases(workspace_id,connection_id,request_id) WHERE connection_id IS NOT NULL;
CREATE INDEX ix_real_case_scope ON evidence_cases(workspace_id,connection_id,id) WHERE connection_id IS NOT NULL;
ALTER TABLE evidence_items ADD COLUMN connection_id uuid, ADD COLUMN post_id uuid,
 ADD COLUMN content_version bigint, ADD COLUMN result_id uuid, ADD COLUMN result_stage text,
 ADD COLUMN snapshot_manifest jsonb, ADD COLUMN captured_by uuid REFERENCES users(id),
 ADD FOREIGN KEY(case_id,workspace_id,connection_id) REFERENCES evidence_cases(id,workspace_id,connection_id),
 ADD FOREIGN KEY(result_id,workspace_id,connection_id,post_id,comment_id,content_version,result_stage)
 REFERENCES ai_stage_results(id,workspace_id,connection_id,post_id,comment_id,content_version,stage),
 ADD CHECK(connection_id IS NULL OR (post_id IS NOT NULL AND comment_id IS NOT NULL AND content_version>0
 AND result_id IS NOT NULL AND result_stage IS NOT NULL AND captured_by IS NOT NULL
 AND captured_at IS NOT NULL AND retention_until IS NOT NULL AND retention_until>captured_at
 AND origin_type='platform_capture' AND sha256_hex IS NOT NULL AND snapshot_manifest IS NOT NULL
 AND jsonb_typeof(snapshot_manifest)='object' AND octet_length(snapshot_manifest::text)<=262144));
CREATE UNIQUE INDEX uq_real_evidence_version ON evidence_items(case_id,comment_id,content_version,result_id) WHERE connection_id IS NOT NULL;
CREATE INDEX ix_real_evidence_page ON evidence_items(case_id,workspace_id,connection_id,id) WHERE connection_id IS NOT NULL;
CREATE INDEX ix_real_evidence_retention ON evidence_items(workspace_id,connection_id,retention_until) WHERE connection_id IS NOT NULL;
CREATE FUNCTION ss_real_evidence_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF OLD.connection_id IS NOT NULL THEN RAISE EXCEPTION 'Captured evidence is immutable' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER guard_real_evidence_update BEFORE UPDATE ON evidence_items FOR EACH ROW EXECUTE FUNCTION ss_real_evidence_immutable();
