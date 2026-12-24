-- SS-012 real analysis contracts; no default model, price, launch or findings.
CREATE TABLE model_registry (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 provider text NOT NULL CHECK(length(provider) BETWEEN 1 AND 64),
 model_id text NOT NULL CHECK(length(model_id) BETWEEN 1 AND 200),
 revision text NOT NULL CHECK(length(revision) BETWEEN 1 AND 128),
 stage text NOT NULL CHECK(stage IN ('text','image','gif','video','fusion')),
 capability_key text NOT NULL CHECK(capability_key ~ '^[0-9a-f]{64}$'),
 verification_source text NOT NULL CHECK(length(verification_source) BETWEEN 1 AND 512),
 verified_at timestamptz NOT NULL,
 enabled boolean NOT NULL DEFAULT false,
 created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(provider,model_id,revision,stage,capability_key), UNIQUE(id,stage)
);
CREATE FUNCTION safesphere_model_revision_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF (to_jsonb(NEW)-'enabled') IS DISTINCT FROM (to_jsonb(OLD)-'enabled') THEN
  RAISE EXCEPTION 'Model revision immutable; create a new revision' USING ERRCODE='23514';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER guard_model_revision BEFORE UPDATE ON model_registry
 FOR EACH ROW EXECUTE FUNCTION safesphere_model_revision_immutable();

CREATE TABLE analysis_run_models (
 job_id uuid NOT NULL REFERENCES analysis_runs(job_id) ON DELETE CASCADE,
 stage text NOT NULL,
 model_revision_id uuid NOT NULL,
 prompt_key text NOT NULL CHECK(prompt_key ~ '^[0-9a-f]{64}$'),
 policy_key text NOT NULL CHECK(policy_key ~ '^[0-9a-f]{64}$'),
 extractor_key text NOT NULL CHECK(extractor_key ~ '^[0-9a-f]{64}$'),
 PRIMARY KEY(job_id,stage),
 FOREIGN KEY(model_revision_id,stage) REFERENCES model_registry(id,stage)
);
CREATE FUNCTION safesphere_run_model_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 RAISE EXCEPTION 'Run model configuration immutable; create a new run' USING ERRCODE='23514';
END $$;
CREATE TRIGGER guard_run_model_update BEFORE UPDATE ON analysis_run_models
 FOR EACH ROW EXECUTE FUNCTION safesphere_run_model_immutable();

ALTER TABLE processing_tasks ADD CONSTRAINT uq_processing_result_scope
 UNIQUE(id,batch_id,workspace_id,connection_id,post_id,comment_id,content_version,pool);
CREATE TABLE ai_stage_results (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 workspace_id uuid NOT NULL,
 connection_id uuid NOT NULL,
 post_id uuid NOT NULL,
 comment_id uuid NOT NULL,
 content_version bigint NOT NULL,
 stage text NOT NULL CHECK(stage IN ('text','image','gif','video','fusion')),
 model_revision_id uuid NOT NULL,
 configuration_key text NOT NULL CHECK(configuration_key ~ '^[0-9a-f]{64}$'),
 input_hash text NOT NULL CHECK(input_hash ~ '^[0-9a-f]{64}$'),
 context_hash text NOT NULL CHECK(context_hash ~ '^[0-9a-f]{64}$'),
 reuse_key text NOT NULL CHECK(reuse_key ~ '^[0-9a-f]{64}$'),
 outcome text NOT NULL CHECK(outcome IN ('succeeded','partial')),
 payload jsonb NOT NULL CHECK(jsonb_typeof(payload)='object' AND octet_length(payload::text)<=32768),
 created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(id,workspace_id,connection_id,post_id,comment_id,content_version,stage),
 FOREIGN KEY(comment_id,content_version,workspace_id,connection_id,post_id)
 REFERENCES comment_versions(comment_id,version,workspace_id,connection_id,post_id) ON DELETE CASCADE,
 FOREIGN KEY(model_revision_id,stage) REFERENCES model_registry(id,stage)
);
CREATE UNIQUE INDEX uq_ai_complete_result_reuse ON ai_stage_results(workspace_id,connection_id,post_id,comment_id,content_version,stage,reuse_key) WHERE outcome='succeeded';
CREATE FUNCTION safesphere_stage_result_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 RAISE EXCEPTION 'Stage result immutable; create a new configuration' USING ERRCODE='23514';
END $$;
CREATE TRIGGER guard_stage_result_update BEFORE UPDATE ON ai_stage_results
 FOR EACH ROW EXECUTE FUNCTION safesphere_stage_result_immutable();

CREATE TABLE ai_stage_result_links (
 task_id uuid PRIMARY KEY,
 batch_id uuid NOT NULL,
 workspace_id uuid NOT NULL,
 connection_id uuid NOT NULL,
 post_id uuid NOT NULL,
 comment_id uuid NOT NULL,
 content_version bigint NOT NULL,
 stage text NOT NULL,
 result_id uuid NOT NULL,
 reused boolean NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(batch_id,comment_id,content_version,stage),
 FOREIGN KEY(task_id,batch_id,workspace_id,connection_id,post_id,comment_id,content_version,stage)
 REFERENCES processing_tasks(id,batch_id,workspace_id,connection_id,post_id,comment_id,content_version,pool) ON DELETE CASCADE,
 FOREIGN KEY(result_id,workspace_id,connection_id,post_id,comment_id,content_version,stage)
 REFERENCES ai_stage_results(id,workspace_id,connection_id,post_id,comment_id,content_version,stage) ON DELETE CASCADE
);
CREATE INDEX ix_ai_result_link_result ON ai_stage_result_links(result_id);
