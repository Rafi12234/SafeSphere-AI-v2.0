-- SS-050 run ownership, independent fresh lane, exact-current outcome projection.
CREATE TABLE analysis_runs (
 job_id uuid PRIMARY KEY,
 workspace_id uuid NOT NULL,
 connection_id uuid NOT NULL,
 post_id uuid NOT NULL,
 profile text NOT NULL CHECK(profile IN ('synthetic','real')),
 configuration_key text NOT NULL CHECK(length(configuration_key)=64),
 status text NOT NULL DEFAULT 'paused' CHECK(status IN ('active','paused','stopped','completed')),
 monitor_enabled boolean NOT NULL DEFAULT false,
 budget_approved boolean NOT NULL DEFAULT false,
 fresh_partial boolean NOT NULL DEFAULT false,
 created_at timestamptz NOT NULL DEFAULT now(),
 updated_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(job_id,workspace_id,connection_id,post_id),
 FOREIGN KEY(job_id,workspace_id,connection_id,post_id) REFERENCES comment_ingestion_jobs(id,workspace_id,connection_id,post_id) ON DELETE CASCADE
);
CREATE UNIQUE INDEX uq_analysis_run_owner ON analysis_runs(workspace_id,post_id) WHERE status IN ('active','paused');
ALTER TABLE analysis_batches ADD COLUMN lane text NOT NULL DEFAULT 'history' CHECK(lane IN ('history','fresh')),
 DROP CONSTRAINT analysis_batches_job_id_page_number_key,
 ADD CONSTRAINT uq_analysis_batch_lane_page UNIQUE(job_id,lane,page_number),
 ADD CONSTRAINT uq_analysis_batch_run UNIQUE(id,job_id);
DROP INDEX uq_analysis_batch_open;
CREATE UNIQUE INDEX uq_analysis_batch_open ON analysis_batches(job_id,lane) WHERE status='open';
ALTER TABLE analysis_batch_members DROP CONSTRAINT analysis_batch_members_outcome_check,
 ADD CONSTRAINT analysis_batch_members_outcome_check CHECK(outcome IN ('pending','analyzed','reused','partial','failed','unavailable','superseded'));
CREATE TABLE analysis_run_current (
 job_id uuid NOT NULL,
 workspace_id uuid NOT NULL,
 connection_id uuid NOT NULL,
 post_id uuid NOT NULL,
 comment_id uuid NOT NULL,
 content_version bigint NOT NULL,
 owner_batch_id uuid NOT NULL,
 outcome text NOT NULL CHECK(outcome IN ('pending','analyzed','reused','partial','failed','unavailable')),
 updated_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(job_id,comment_id),
 FOREIGN KEY(job_id,workspace_id,connection_id,post_id) REFERENCES analysis_runs(job_id,workspace_id,connection_id,post_id) ON DELETE CASCADE,
 FOREIGN KEY(owner_batch_id,workspace_id,connection_id,post_id) REFERENCES analysis_batches(id,workspace_id,connection_id,post_id) ON DELETE CASCADE,
 FOREIGN KEY(owner_batch_id,job_id) REFERENCES analysis_batches(id,job_id) ON DELETE CASCADE,
 FOREIGN KEY(owner_batch_id,comment_id,content_version) REFERENCES analysis_batch_members(batch_id,comment_id,content_version) ON DELETE CASCADE,
 FOREIGN KEY(comment_id,content_version,workspace_id,connection_id,post_id) REFERENCES comment_versions(comment_id,version,workspace_id,connection_id,post_id) ON DELETE CASCADE
);
CREATE INDEX ix_analysis_current_outcome ON analysis_run_current(job_id,outcome);
CREATE TABLE analysis_stage_receipts (
 batch_id uuid NOT NULL,
 comment_id uuid NOT NULL,
 content_version bigint NOT NULL,
 stage text NOT NULL,
 adapter_kind text NOT NULL CHECK(adapter_kind='synthetic'),
 outcome text NOT NULL CHECK(outcome IN ('succeeded','reused','partial','failed','unavailable')),
 created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(batch_id,comment_id,content_version,stage),
 FOREIGN KEY(batch_id,comment_id,content_version,stage) REFERENCES analysis_batch_stages(batch_id,comment_id,content_version,stage) ON DELETE CASCADE
);
