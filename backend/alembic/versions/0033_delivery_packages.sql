-- SS-033: exact manually exported packages, step-up approval and append-only receipts.
CREATE TABLE report_delivery_packages (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),workspace_id uuid NOT NULL,connection_id uuid NOT NULL,case_id uuid NOT NULL,
 report_id uuid NOT NULL,actor_user_id uuid NOT NULL REFERENCES users(id),request_id uuid NOT NULL,request_hash text NOT NULL CHECK(request_hash ~ '^[0-9a-f]{64}$'),
 case_revision bigint NOT NULL CHECK(case_revision>0),package_manifest jsonb NOT NULL CHECK(octet_length(package_manifest::text)<=10000),
 package_hash text NOT NULL CHECK(package_hash ~ '^[0-9a-f]{64}$'),expires_at timestamptz NOT NULL,created_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(report_id,workspace_id,connection_id,case_id) REFERENCES report_versions(id,workspace_id,connection_id,case_id),
 UNIQUE(workspace_id,connection_id,actor_user_id,request_id),UNIQUE(id,package_hash)
);
CREATE INDEX ix_delivery_package_report ON report_delivery_packages(workspace_id,connection_id,report_id,actor_user_id,created_at DESC);
CREATE TABLE report_package_approvals (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),package_id uuid NOT NULL,package_hash text NOT NULL,
 actor_user_id uuid NOT NULL REFERENCES users(id),session_id uuid NOT NULL,consent boolean NOT NULL CHECK(consent),
 approved_at timestamptz NOT NULL DEFAULT now(),expires_at timestamptz NOT NULL,revoked_at timestamptz,
 FOREIGN KEY(package_id,package_hash) REFERENCES report_delivery_packages(id,package_hash),
 UNIQUE(id,package_id),CHECK(expires_at>approved_at)
);
CREATE UNIQUE INDEX uq_package_active_approval ON report_package_approvals(package_id) WHERE revoked_at IS NULL;
CREATE TABLE report_package_receipts (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),package_id uuid NOT NULL REFERENCES report_delivery_packages(id),
 approval_id uuid,actor_user_id uuid NOT NULL REFERENCES users(id),request_id uuid NOT NULL,
 event_type text NOT NULL CHECK(event_type IN ('export_prepared','user_reported_submitted','user_reported_acknowledged','user_reported_failed')),
 external_reference text CHECK(length(external_reference)<=200),note text CHECK(length(note)<=500),created_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(approval_id,package_id) REFERENCES report_package_approvals(id,package_id),
 UNIQUE(package_id,request_id),CHECK((event_type='export_prepared')=(approval_id IS NOT NULL)),
 CHECK(event_type<>'export_prepared' OR (external_reference IS NULL AND note IS NULL))
);
CREATE INDEX ix_package_receipts ON report_package_receipts(package_id,created_at DESC);
CREATE FUNCTION ss_package_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'Package/receipt is immutable' USING ERRCODE='23514'; END $$;
CREATE TRIGGER guard_report_package BEFORE UPDATE ON report_delivery_packages FOR EACH ROW EXECUTE FUNCTION ss_package_immutable();
CREATE TRIGGER guard_report_package_receipt BEFORE UPDATE ON report_package_receipts FOR EACH ROW EXECUTE FUNCTION ss_package_immutable();
CREATE FUNCTION ss_package_approval_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF (to_jsonb(NEW)-'revoked_at') IS DISTINCT FROM (to_jsonb(OLD)-'revoked_at')
    OR OLD.revoked_at IS NOT NULL OR NEW.revoked_at IS NULL THEN
    RAISE EXCEPTION 'Approval immutable except one revocation' USING ERRCODE='23514';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER guard_report_package_approval BEFORE UPDATE ON report_package_approvals FOR EACH ROW EXECUTE FUNCTION ss_package_approval_guard();
