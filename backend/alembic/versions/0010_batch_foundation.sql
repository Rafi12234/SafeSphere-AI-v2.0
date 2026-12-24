-- D13/SS-050 foundation. Existing jobs are retrieval-only, never fabricated analysis.
ALTER TABLE comment_ingestion_jobs
 ADD COLUMN execution_kind text NOT NULL DEFAULT 'preparation' CHECK (execution_kind IN ('preparation','analysis')),
 ADD COLUMN analysis_partial boolean NOT NULL DEFAULT false,
 ADD CONSTRAINT uq_ingestion_job_scope UNIQUE (id,workspace_id,connection_id,post_id),
 ADD CONSTRAINT ck_analysis_history_only CHECK (execution_kind='preparation' OR sync_mode='history'),
 DROP CONSTRAINT ck_comment_ingestion_status,
 ADD CONSTRAINT ck_comment_ingestion_status CHECK (status IN ('pending','running','retry','awaiting_analysis','completed','failed','cancelled')),
 ADD CONSTRAINT ck_analysis_wait_kind CHECK (status<>'awaiting_analysis' OR execution_kind='analysis');
DROP INDEX uq_comment_ingestion_active_post;
CREATE UNIQUE INDEX uq_comment_ingestion_active_post ON comment_ingestion_jobs(workspace_id,post_id)
 WHERE status IN ('pending','running','retry','awaiting_analysis');
CREATE TABLE analysis_batches (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 job_id uuid NOT NULL,
 workspace_id uuid NOT NULL,
 connection_id uuid NOT NULL,
 post_id uuid NOT NULL,
 page_number bigint NOT NULL CHECK (page_number>0),
 status text NOT NULL DEFAULT 'open' CHECK (status IN ('open','closed','cancelled')),
 member_count integer NOT NULL CHECK (member_count BETWEEN 0 AND 100),
 created_at timestamptz NOT NULL DEFAULT now(),
 closed_at timestamptz,
 UNIQUE (job_id,page_number),
 UNIQUE (id,workspace_id,connection_id,post_id),
 FOREIGN KEY (job_id,workspace_id,connection_id,post_id) REFERENCES comment_ingestion_jobs(id,workspace_id,connection_id,post_id) ON DELETE CASCADE
);
CREATE UNIQUE INDEX uq_analysis_batch_open ON analysis_batches(job_id) WHERE status='open';
CREATE TABLE analysis_batch_members (
 batch_id uuid NOT NULL,
 workspace_id uuid NOT NULL,
 connection_id uuid NOT NULL,
 post_id uuid NOT NULL,
 comment_id uuid NOT NULL,
 content_version bigint NOT NULL,
 outcome text NOT NULL DEFAULT 'pending' CHECK (outcome IN ('pending','analyzed','reused','partial','failed','unavailable')),
 PRIMARY KEY (batch_id,comment_id,content_version),
 FOREIGN KEY (batch_id,workspace_id,connection_id,post_id) REFERENCES analysis_batches(id,workspace_id,connection_id,post_id) ON DELETE CASCADE,
 FOREIGN KEY (comment_id,content_version,workspace_id,connection_id,post_id) REFERENCES comment_versions(comment_id,version,workspace_id,connection_id,post_id) ON DELETE CASCADE
);
CREATE TABLE analysis_batch_stages (
 batch_id uuid NOT NULL,
 comment_id uuid NOT NULL,
 content_version bigint NOT NULL,
 stage text NOT NULL CHECK (stage IN ('text','image','gif','video','fusion','unknown_media')),
 status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','running','retry','succeeded','reused','partial','failed','unavailable')),
 PRIMARY KEY (batch_id,comment_id,content_version,stage),
 FOREIGN KEY (batch_id,comment_id,content_version) REFERENCES analysis_batch_members(batch_id,comment_id,content_version) ON DELETE CASCADE
);
