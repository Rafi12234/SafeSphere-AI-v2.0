-- SS-029: separately approved metered A5 reference selection, bounded turn retention.
ALTER TABLE model_registry DROP CONSTRAINT model_registry_stage_check;
ALTER TABLE model_registry ADD CHECK(stage IN ('text','image','gif','video','fusion','report','copilot'));
CREATE TABLE ai_copilot_approvals (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),model_revision_id uuid NOT NULL REFERENCES model_registry(id),
 price_id uuid NOT NULL REFERENCES ai_price_catalog(id),prompt_key text NOT NULL CHECK(prompt_key ~ '^[0-9a-f]{64}$'),
 evaluation_artifact_hash text NOT NULL CHECK(evaluation_artifact_hash ~ '^[0-9a-f]{64}$'),
 max_input_tokens integer NOT NULL CHECK(max_input_tokens BETWEEN 4096 AND 131072),
 max_output_tokens integer NOT NULL CHECK(max_output_tokens BETWEEN 128 AND 2048),
 approved_at timestamptz NOT NULL,expires_at timestamptz NOT NULL CHECK(expires_at>approved_at),revoked_at timestamptz
);
CREATE TRIGGER guard_a5_approval BEFORE UPDATE ON ai_copilot_approvals FOR EACH ROW EXECUTE FUNCTION safesphere_ai_approval_immutable();
CREATE TABLE ai_copilot_transfer_approvals (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),workspace_id uuid NOT NULL,connection_id uuid NOT NULL,
 approved_by uuid NOT NULL REFERENCES users(id),prompt_key text NOT NULL CHECK(prompt_key ~ '^[0-9a-f]{64}$'),
 approved_at timestamptz NOT NULL,expires_at timestamptz NOT NULL CHECK(expires_at>approved_at),revoked_at timestamptz,
 FOREIGN KEY(connection_id,workspace_id) REFERENCES social_connections(id,workspace_id)
);
CREATE TRIGGER guard_a5_transfer BEFORE UPDATE ON ai_copilot_transfer_approvals FOR EACH ROW EXECUTE FUNCTION safesphere_ai_approval_immutable();
CREATE TABLE a5_turns (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),workspace_id uuid NOT NULL,connection_id uuid NOT NULL,
 actor_user_id uuid NOT NULL REFERENCES users(id),request_id uuid NOT NULL,request_hash text NOT NULL CHECK(request_hash ~ '^[0-9a-f]{64}$'),
 server text NOT NULL CHECK(server IN ('social','safety','policy')),tool text NOT NULL,arguments jsonb NOT NULL CHECK(octet_length(arguments::text)<=20000),
 question text CHECK(length(question)<=1200),mode text NOT NULL CHECK(mode IN ('local','ai')),
 status text NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','preparing','submitted','ready','ambiguous','failed','expired')),
 context_hash text CHECK(context_hash ~ '^[0-9a-f]{64}$'),selection jsonb,
 approval_id uuid REFERENCES ai_copilot_approvals(id),transfer_id uuid REFERENCES ai_copilot_transfer_approvals(id),price_id uuid REFERENCES ai_price_catalog(id),
 cap_usd numeric NOT NULL DEFAULT 0 CHECK(cap_usd>=0),reserved_usd numeric NOT NULL DEFAULT 0 CHECK(reserved_usd>=0),
 lease_owner text,lease_until timestamptz,error_code text,retention_until timestamptz NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),updated_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(connection_id,workspace_id) REFERENCES social_connections(id,workspace_id),
 UNIQUE(workspace_id,connection_id,actor_user_id,request_id),
 CHECK((lease_owner IS NULL)=(lease_until IS NULL))
);
CREATE INDEX ix_a5_due ON a5_turns(status,created_at,id) WHERE status IN ('pending','preparing','submitted');
CREATE INDEX ix_a5_actor ON a5_turns(workspace_id,connection_id,actor_user_id,created_at DESC,id);
CREATE UNIQUE INDEX uq_a5_active_actor ON a5_turns(workspace_id,connection_id,actor_user_id) WHERE status IN ('pending','preparing','submitted','ambiguous');
CREATE TABLE ai_copilot_cost_events (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),turn_id uuid NOT NULL UNIQUE REFERENCES a5_turns(id),price_id uuid NOT NULL REFERENCES ai_price_catalog(id),
 provider_request_id text NOT NULL UNIQUE,units jsonb NOT NULL CHECK(jsonb_typeof(units)='object'),
 direct_usd numeric NOT NULL CHECK(direct_usd>=0),markup_usd numeric NOT NULL CHECK(markup_usd>=0),
 total_usd numeric NOT NULL CHECK(total_usd=direct_usd+markup_usd),created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TRIGGER guard_a5_cost_event BEFORE UPDATE ON ai_copilot_cost_events FOR EACH ROW EXECUTE FUNCTION safesphere_cost_immutable();
