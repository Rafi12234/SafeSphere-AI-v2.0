-- SS-046 durable scoped task envelopes and at-least-once dispatch.
ALTER TABLE outbox_events ADD CONSTRAINT uq_outbox_scoped_version UNIQUE(id,workspace_id,connection_id,post_id,comment_id,content_version);
CREATE TABLE processing_tasks (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 workspace_id uuid NOT NULL,
 connection_id uuid NOT NULL,
 post_id uuid NOT NULL,
 comment_id uuid NOT NULL,
 content_version bigint NOT NULL,
 outbox_event_id uuid,
 batch_id uuid,
 pool text NOT NULL CHECK(pool IN ('route','text','image','gif','video','fusion')),
 task_key text NOT NULL UNIQUE,
 status text NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','running','retry','completed','dead','cancelled')),
 attempts integer NOT NULL DEFAULT 0 CHECK(attempts>=0),
 available_at timestamptz NOT NULL DEFAULT now(),
 lease_owner text,
 lease_until timestamptz,
 last_error text,
 created_at timestamptz NOT NULL DEFAULT now(),
 finished_at timestamptz,
 CHECK((pool='route' AND outbox_event_id IS NOT NULL AND batch_id IS NULL)
    OR (pool<>'route' AND outbox_event_id IS NULL AND batch_id IS NOT NULL)),
 CHECK((status='running' AND lease_owner IS NOT NULL AND lease_until IS NOT NULL)
    OR (status<>'running' AND lease_owner IS NULL AND lease_until IS NULL)),
 FOREIGN KEY(comment_id,content_version,workspace_id,connection_id,post_id)
 REFERENCES comment_versions(comment_id,version,workspace_id,connection_id,post_id) ON DELETE CASCADE,
 FOREIGN KEY(outbox_event_id,workspace_id,connection_id,post_id,comment_id,content_version)
 REFERENCES outbox_events(id,workspace_id,connection_id,post_id,comment_id,content_version) ON DELETE CASCADE,
 FOREIGN KEY(batch_id,workspace_id,connection_id,post_id)
 REFERENCES analysis_batches(id,workspace_id,connection_id,post_id) ON DELETE CASCADE,
 FOREIGN KEY(batch_id,comment_id,content_version,pool)
 REFERENCES analysis_batch_stages(batch_id,comment_id,content_version,stage) ON DELETE CASCADE
);
CREATE INDEX ix_processing_due ON processing_tasks(pool,available_at,id) WHERE status IN ('pending','retry','running');
CREATE INDEX ix_processing_scope ON processing_tasks(workspace_id,connection_id,post_id,status);
CREATE UNIQUE INDEX uq_processing_route ON processing_tasks(outbox_event_id) WHERE outbox_event_id IS NOT NULL;
CREATE UNIQUE INDEX uq_processing_stage ON processing_tasks(batch_id,comment_id,content_version,pool) WHERE batch_id IS NOT NULL;
