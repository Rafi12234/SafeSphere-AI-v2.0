-- SS-023 public official corpus only. No private evidence, default approvals or seeded law text.
CREATE TABLE policy_sources (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 source_key text NOT NULL UNIQUE CHECK(source_key ~ '^[a-z0-9_-]{1,100}$'),
 canonical_url text NOT NULL CHECK(length(canonical_url)<=2048),
 issuer text NOT NULL CHECK(length(issuer) BETWEEN 1 AND 200),
 jurisdiction text NOT NULL CHECK(jurisdiction='BD'),
 kind text NOT NULL CHECK(kind IN ('statute','amendment','official_guidance','intake')),
 created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE policy_source_versions (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 source_id uuid NOT NULL REFERENCES policy_sources(id),
 title text NOT NULL CHECK(length(title) BETWEEN 1 AND 300),
 language text NOT NULL CHECK(language IN ('bn','en')),
 published_on date, effective_from date NOT NULL,effective_until date,
 retrieved_at timestamptz NOT NULL,
 source_sha256 text NOT NULL CHECK(source_sha256 ~ '^[0-9a-f]{64}$'),
 rights_basis text NOT NULL CHECK(length(rights_basis) BETWEEN 1 AND 2000),
 document_text text NOT NULL CHECK(octet_length(document_text) BETWEEN 1 AND 4000000),
 document_sha256 text NOT NULL CHECK(document_sha256 ~ '^[0-9a-f]{64}$'),
 parser_version text NOT NULL,
 status text NOT NULL DEFAULT 'draft' CHECK(status IN ('draft','approved','superseded','withdrawn')),
 supersedes_id uuid REFERENCES policy_source_versions(id),
 reviewed_by text, second_reviewer text, reviewed_at timestamptz, fresh_until timestamptz,
 review_reason text,
 created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(source_id,source_sha256,document_sha256,effective_from),
 CHECK(effective_until IS NULL OR effective_until>effective_from),
 CHECK(status='draft' OR (reviewed_by IS NOT NULL AND second_reviewer IS NOT NULL
 AND reviewed_by<>second_reviewer AND reviewed_at IS NOT NULL AND fresh_until>reviewed_at AND review_reason IS NOT NULL))
);
CREATE INDEX ix_policy_applicable ON policy_source_versions(source_id,status,effective_from,effective_until,fresh_until);
CREATE FUNCTION ss_policy_source_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'Source metadata immutable; register new version' USING ERRCODE='23514'; END $$;
CREATE TRIGGER guard_policy_source BEFORE UPDATE ON policy_sources FOR EACH ROW EXECUTE FUNCTION ss_policy_source_immutable();
CREATE FUNCTION ss_policy_version_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF (to_jsonb(NEW)-ARRAY['status','reviewed_by','second_reviewer','reviewed_at','fresh_until','review_reason']) IS DISTINCT FROM
    (to_jsonb(OLD)-ARRAY['status','reviewed_by','second_reviewer','reviewed_at','fresh_until','review_reason'])
 OR NOT ((OLD.status='draft' AND NEW.status='approved') OR (OLD.status='approved' AND NEW.status IN ('withdrawn','superseded','approved'))) THEN
   RAISE EXCEPTION 'Invalid immutable source lifecycle' USING ERRCODE='23514';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER guard_policy_version BEFORE UPDATE ON policy_source_versions FOR EACH ROW EXECUTE FUNCTION ss_policy_version_guard();
CREATE TABLE policy_review_events (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),version_id uuid NOT NULL REFERENCES policy_source_versions(id),
 action text NOT NULL CHECK(action IN ('approved','refreshed','withdrawn','superseded')),
 reviewer text NOT NULL, second_reviewer text NOT NULL, reason text NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(), CHECK(reviewer<>second_reviewer)
);
