-- SS-016 dormant A1 provider adapter: no approvals, keys or prices seeded.
CREATE TABLE ai_a1_model_approvals (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 model_revision_id uuid NOT NULL REFERENCES model_registry(id),
 price_id uuid NOT NULL REFERENCES ai_price_catalog(id),
 prompt_key text NOT NULL CHECK(prompt_key ~ '^[0-9a-f]{64}$'),
 policy_key text NOT NULL CHECK(policy_key ~ '^[0-9a-f]{64}$'),
 extractor_key text NOT NULL CHECK(extractor_key ~ '^[0-9a-f]{64}$'),
 evaluation_artifact_hash text NOT NULL CHECK(evaluation_artifact_hash ~ '^[0-9a-f]{64}$'),
 max_input_tokens integer NOT NULL CHECK(max_input_tokens BETWEEN 4096 AND 131072),
 max_output_tokens integer NOT NULL CHECK(max_output_tokens BETWEEN 256 AND 4096),
 approved_at timestamptz NOT NULL,
 expires_at timestamptz NOT NULL CHECK(expires_at>approved_at),
 revoked_at timestamptz,
 UNIQUE(model_revision_id,price_id,prompt_key,policy_key,extractor_key,approved_at)
);
CREATE TABLE ai_text_transfer_approvals (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 workspace_id uuid NOT NULL,
 connection_id uuid NOT NULL,
 provider text NOT NULL CHECK(provider='openai'),
 policy_key text NOT NULL CHECK(policy_key ~ '^[0-9a-f]{64}$'),
 approved_by uuid NOT NULL,
 approved_at timestamptz NOT NULL,
 expires_at timestamptz NOT NULL CHECK(expires_at>approved_at),
 revoked_at timestamptz,
 FOREIGN KEY(connection_id,workspace_id) REFERENCES social_connections(id,workspace_id) ON DELETE CASCADE,
 FOREIGN KEY(workspace_id,approved_by) REFERENCES workspace_memberships(workspace_id,user_id)
);
CREATE INDEX ix_ai_transfer_approval_scope ON ai_text_transfer_approvals(workspace_id,connection_id,provider,policy_key);
CREATE FUNCTION safesphere_ai_approval_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF (to_jsonb(NEW)-'revoked_at') IS DISTINCT FROM (to_jsonb(OLD)-'revoked_at')
    OR (OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS DISTINCT FROM OLD.revoked_at) THEN
  RAISE EXCEPTION 'Approval immutable; issue a new approval' USING ERRCODE='23514';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER guard_a1_model_approval BEFORE UPDATE ON ai_a1_model_approvals
 FOR EACH ROW EXECUTE FUNCTION safesphere_ai_approval_immutable();
CREATE TRIGGER guard_a1_transfer_approval BEFORE UPDATE ON ai_text_transfer_approvals
 FOR EACH ROW EXECUTE FUNCTION safesphere_ai_approval_immutable();
