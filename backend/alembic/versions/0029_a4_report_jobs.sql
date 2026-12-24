-- SS-026: report jobs, exact version provenance and independent metered A4 route.
ALTER TABLE model_registry DROP CONSTRAINT model_registry_stage_check;
ALTER TABLE model_registry ADD CHECK(stage IN ('text','image','gif','video','fusion','report'));
CREATE TABLE ai_report_approvals (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),model_revision_id uuid NOT NULL REFERENCES model_registry(id),
 price_id uuid NOT NULL REFERENCES ai_price_catalog(id),
 prompt_key text NOT NULL CHECK(prompt_key ~ '^[0-9a-f]{64}$'),
 evaluation_artifact_hash text NOT NULL CHECK(evaluation_artifact_hash ~ '^[0-9a-f]{64}$'),
 max_input_tokens integer NOT NULL CHECK(max_input_tokens BETWEEN 4096 AND 131072),
 max_output_tokens integer NOT NULL CHECK(max_output_tokens BETWEEN 128 AND 8192),
 approved_at timestamptz NOT NULL,expires_at timestamptz NOT NULL CHECK(expires_at>approved_at),revoked_at timestamptz
);
CREATE TRIGGER guard_report_approval BEFORE UPDATE ON ai_report_approvals FOR EACH ROW EXECUTE FUNCTION safesphere_ai_approval_immutable();
CREATE TABLE ai_report_transfer_approvals (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),workspace_id uuid NOT NULL,connection_id uuid NOT NULL,
 approved_by uuid NOT NULL REFERENCES users(id),prompt_key text NOT NULL CHECK(prompt_key ~ '^[0-9a-f]{64}$'),
 approved_at timestamptz NOT NULL,expires_at timestamptz NOT NULL CHECK(expires_at>approved_at),revoked_at timestamptz,
 FOREIGN KEY(connection_id,workspace_id) REFERENCES social_connections(id,workspace_id)
);
CREATE TRIGGER guard_report_transfer BEFORE UPDATE ON ai_report_transfer_approvals FOR EACH ROW EXECUTE FUNCTION safesphere_ai_approval_immutable();
CREATE TABLE a4_report_jobs (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),workspace_id uuid NOT NULL,connection_id uuid NOT NULL,case_id uuid NOT NULL,
 request_id uuid NOT NULL,request_hash text NOT NULL CHECK(request_hash ~ '^[0-9a-f]{64}$'),
 actor_user_id uuid NOT NULL REFERENCES users(id),case_revision bigint NOT NULL CHECK(case_revision>0),
 mode text NOT NULL CHECK(mode IN ('local','ai')),
 status text NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','submitted','ambiguous','rendering','ready','failed')),
 input_manifest jsonb NOT NULL CHECK(jsonb_typeof(input_manifest)='object' AND octet_length(input_manifest::text)<=500000),
 input_hash text NOT NULL CHECK(input_hash ~ '^[0-9a-f]{64}$'),
 retention_until timestamptz NOT NULL,
 approval_id uuid REFERENCES ai_report_approvals(id),transfer_id uuid REFERENCES ai_report_transfer_approvals(id),
 price_id uuid REFERENCES ai_price_catalog(id),
 max_charge_usd numeric NOT NULL DEFAULT 0 CHECK(max_charge_usd>=0),
 reserved_usd numeric NOT NULL DEFAULT 0 CHECK(reserved_usd>=0),
 focus jsonb,report_id uuid NOT NULL UNIQUE DEFAULT gen_random_uuid(),
 pdf_key text,pdf_sha256 text,pdf_size bigint,
 lease_owner text,lease_until timestamptz,error_code text,
 created_at timestamptz NOT NULL DEFAULT now(),updated_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(workspace_id,connection_id,request_id),
 UNIQUE(id,workspace_id,connection_id,case_id),
 FOREIGN KEY(case_id,workspace_id,connection_id) REFERENCES evidence_cases(id,workspace_id,connection_id),
 CHECK((lease_owner IS NULL)=(lease_until IS NULL)),
 CHECK((pdf_key IS NULL AND pdf_sha256 IS NULL AND pdf_size IS NULL) OR
       (pdf_key IS NOT NULL AND pdf_sha256 ~ '^[0-9a-f]{64}$' AND pdf_size BETWEEN 1 AND 8388608))
);
CREATE UNIQUE INDEX uq_a4_active_case ON a4_report_jobs(case_id) WHERE status IN ('pending','submitted','ambiguous','rendering');
CREATE INDEX ix_a4_job_due ON a4_report_jobs(status,created_at,id) WHERE status IN ('pending','rendering');
CREATE INDEX ix_a4_case_jobs ON a4_report_jobs(case_id,workspace_id,connection_id,id);
CREATE TABLE ai_report_cost_events (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),job_id uuid NOT NULL UNIQUE REFERENCES a4_report_jobs(id),
 price_id uuid NOT NULL REFERENCES ai_price_catalog(id),
 provider_request_id text NOT NULL UNIQUE,units jsonb NOT NULL CHECK(jsonb_typeof(units)='object'),
 direct_usd numeric NOT NULL CHECK(direct_usd>=0),markup_usd numeric NOT NULL CHECK(markup_usd>=0),
 total_usd numeric NOT NULL CHECK(total_usd=direct_usd+markup_usd),created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TRIGGER guard_a4_cost_event BEFORE UPDATE ON ai_report_cost_events FOR EACH ROW EXECUTE FUNCTION safesphere_cost_immutable();
ALTER TABLE report_versions ADD COLUMN connection_id uuid,ADD COLUMN report_job_id uuid UNIQUE,
 ADD COLUMN report_manifest jsonb,ADD COLUMN manifest_hash text,ADD COLUMN document_size bigint,
 ADD COLUMN retention_until timestamptz,
 ADD FOREIGN KEY(case_id,workspace_id,connection_id) REFERENCES evidence_cases(id,workspace_id,connection_id),
 ADD FOREIGN KEY(report_job_id,workspace_id,connection_id,case_id) REFERENCES a4_report_jobs(id,workspace_id,connection_id,case_id),
 ADD CHECK(connection_id IS NULL OR (report_job_id IS NOT NULL AND report_manifest IS NOT NULL
 AND manifest_hash ~ '^[0-9a-f]{64}$' AND document_storage_key IS NOT NULL AND document_sha256 ~ '^[0-9a-f]{64}$'
 AND document_size BETWEEN 1 AND 8388608 AND retention_until IS NOT NULL));
CREATE INDEX ix_real_reports ON report_versions(case_id,workspace_id,connection_id,version_number DESC) WHERE connection_id IS NOT NULL;
CREATE FUNCTION ss_report_version_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF OLD.connection_id IS NOT NULL AND
   (to_jsonb(NEW)-ARRAY['status','approved_by','approved_at']) IS DISTINCT FROM
   (to_jsonb(OLD)-ARRAY['status','approved_by','approved_at']) THEN
     RAISE EXCEPTION 'Report version immutable' USING ERRCODE='23514';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER guard_real_report_version BEFORE UPDATE ON report_versions FOR EACH ROW EXECUTE FUNCTION ss_report_version_immutable();
