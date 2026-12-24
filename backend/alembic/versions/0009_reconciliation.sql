-- SS-007 bounded reconciliation, no invented historical coverage.
ALTER TABLE comment_ingestion_jobs
 ADD COLUMN sync_mode text NOT NULL DEFAULT 'history' CHECK (sync_mode IN ('history','window')),
 ADD COLUMN page_budget integer CHECK (page_budget BETWEEN 1 AND 10),
 ADD COLUMN cursor_restarts integer NOT NULL DEFAULT 0 CHECK (cursor_restarts BETWEEN 0 AND 1),
 ADD COLUMN coverage text CHECK (coverage IN ('exhausted','bounded','incomplete')),
 ADD CONSTRAINT ck_sync_page_budget CHECK ((sync_mode='history' AND page_budget IS NULL) OR (sync_mode='window' AND page_budget IS NOT NULL));
ALTER TABLE post_sync_state ADD COLUMN last_window_success_at timestamptz;
CREATE TABLE post_sync_schedules (
 post_id uuid PRIMARY KEY,
 workspace_id uuid NOT NULL,
 connection_id uuid NOT NULL,
 enabled boolean NOT NULL DEFAULT false,
 interval_minutes integer NOT NULL CHECK (interval_minutes BETWEEN 15 AND 1440),
 page_budget integer NOT NULL CHECK (page_budget BETWEEN 1 AND 10),
 next_due_at timestamptz NOT NULL,
 updated_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(post_id,workspace_id,connection_id) REFERENCES social_posts(id,workspace_id,connection_id) ON DELETE CASCADE
);
CREATE INDEX ix_post_sync_schedules_due ON post_sync_schedules(next_due_at,post_id) WHERE enabled;
