-- SS-013. No seeded price, budget, monetary authorization or provider charge.
CREATE TABLE ai_price_catalog (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 model_revision_id uuid NOT NULL REFERENCES model_registry(id),
 mode text NOT NULL CHECK(mode IN ('online','batch','internal')),
 currency text NOT NULL CHECK(currency='USD'),
 rates jsonb NOT NULL CHECK(jsonb_typeof(rates)='object' AND octet_length(rates::text)<=4096),
 markup_eligible boolean NOT NULL,
 source text NOT NULL CHECK(length(source) BETWEEN 1 AND 512),
 effective_at timestamptz NOT NULL,
 verified_at timestamptz NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(model_revision_id,mode,effective_at)
);
CREATE TABLE ai_workspace_budgets (
 workspace_id uuid PRIMARY KEY REFERENCES workspaces(id) ON DELETE CASCADE,
 cap_usd numeric NOT NULL CHECK(cap_usd>=0 AND cap_usd<1000000000),
 reserved_usd numeric NOT NULL DEFAULT 0 CHECK(reserved_usd>=0),
 spent_usd numeric NOT NULL DEFAULT 0 CHECK(spent_usd>=0),
 approved_at timestamptz NOT NULL
);
CREATE TABLE ai_run_budgets (
 job_id uuid PRIMARY KEY,
 workspace_id uuid NOT NULL,
 connection_id uuid NOT NULL,
 post_id uuid NOT NULL,
 cap_usd numeric NOT NULL CHECK(cap_usd>=0 AND cap_usd<1000000000),
 reserved_usd numeric NOT NULL DEFAULT 0 CHECK(reserved_usd>=0),
 spent_usd numeric NOT NULL DEFAULT 0 CHECK(spent_usd>=0),
 approved_at timestamptz NOT NULL,
 UNIQUE(job_id,workspace_id),
 FOREIGN KEY(job_id,workspace_id,connection_id,post_id)
 REFERENCES analysis_runs(job_id,workspace_id,connection_id,post_id) ON DELETE CASCADE
);
CREATE TABLE ai_cost_reservations (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 task_id uuid NOT NULL,
 batch_id uuid NOT NULL,
 workspace_id uuid NOT NULL,
 connection_id uuid NOT NULL,
 post_id uuid NOT NULL,
 comment_id uuid NOT NULL,
 content_version bigint NOT NULL,
 stage text NOT NULL,
 job_id uuid NOT NULL,
 task_attempt integer NOT NULL CHECK(task_attempt>0),
 lease_owner text NOT NULL,
 call_key text NOT NULL CHECK(length(call_key) BETWEEN 1 AND 128),
 stage_reuse_key text NOT NULL CHECK(stage_reuse_key ~ '^[0-9a-f]{64}$'),
 price_id uuid NOT NULL REFERENCES ai_price_catalog(id),
 max_units jsonb NOT NULL CHECK(jsonb_typeof(max_units)='object'),
 max_direct_usd numeric NOT NULL CHECK(max_direct_usd>=0),
 reserved_usd numeric NOT NULL CHECK(reserved_usd>=0),
 status text NOT NULL CHECK(status IN ('reserved','submitted','ambiguous','settled','released')),
 created_at timestamptz NOT NULL DEFAULT now(),
 submitted_at timestamptz,
 finished_at timestamptz,
 UNIQUE(task_id,task_attempt,call_key),
 UNIQUE(id,task_id),
 FOREIGN KEY(task_id,batch_id,workspace_id,connection_id,post_id,comment_id,content_version,stage)
 REFERENCES processing_tasks(id,batch_id,workspace_id,connection_id,post_id,comment_id,content_version,pool),
 FOREIGN KEY(job_id,workspace_id) REFERENCES ai_run_budgets(job_id,workspace_id),
 FOREIGN KEY(batch_id,job_id) REFERENCES analysis_batches(id,job_id),
 FOREIGN KEY(job_id,workspace_id,connection_id,post_id) REFERENCES analysis_runs(job_id,workspace_id,connection_id,post_id)
);
CREATE INDEX ix_ai_cost_pending ON ai_cost_reservations(workspace_id,status,created_at)
 WHERE status IN ('reserved','submitted','ambiguous');
CREATE TABLE ai_cost_events (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 reservation_id uuid NOT NULL UNIQUE,
 task_id uuid NOT NULL,
 provider text NOT NULL CHECK(length(provider) BETWEEN 1 AND 64),
 provider_request_id text NOT NULL CHECK(length(provider_request_id) BETWEEN 1 AND 256),
 units jsonb NOT NULL CHECK(jsonb_typeof(units)='object'),
 direct_usd numeric NOT NULL CHECK(direct_usd>=0),
 markup_usd numeric NOT NULL CHECK(markup_usd>=0),
 total_usd numeric NOT NULL CHECK(total_usd=direct_usd+markup_usd),
 created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(provider,provider_request_id),
 UNIQUE(id,task_id),
 FOREIGN KEY(reservation_id,task_id) REFERENCES ai_cost_reservations(id,task_id)
);
CREATE FUNCTION safesphere_cost_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 RAISE EXCEPTION 'Pricing and cost events immutable; use a new version or reconciliation adjustment' USING ERRCODE='23514';
END $$;
CREATE TRIGGER guard_ai_price_update BEFORE UPDATE ON ai_price_catalog
 FOR EACH ROW EXECUTE FUNCTION safesphere_cost_immutable();
CREATE TRIGGER guard_ai_cost_event_update BEFORE UPDATE ON ai_cost_events
 FOR EACH ROW EXECUTE FUNCTION safesphere_cost_immutable();

-- Historical SS-012 contract results (if any) remain readable. Enforce new
-- writes through the application writer; no migration fabricates a cost.
ALTER TABLE ai_stage_result_links ADD COLUMN cost_event_id uuid;
ALTER TABLE ai_stage_result_links ADD CONSTRAINT fk_stage_cost_event
 FOREIGN KEY(cost_event_id,task_id) REFERENCES ai_cost_events(id,task_id);
