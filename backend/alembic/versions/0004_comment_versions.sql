-- SS-008 additive DDL. Execute only after stopping old API and workers.
-- Alembic executes the same statements in its transaction.
-- For manual Neon SQL: verify revision 0003_comment_attachments, back up,
-- wrap in BEGIN/COMMIT and update alembic_version after verification.
ALTER TABLE social_comments
    ADD COLUMN first_seen_at timestamptz,
    ADD COLUMN last_seen_at timestamptz,
    ADD COLUMN parent_provider_id text,
    ADD COLUMN content_hash text,
    ADD COLUMN current_version bigint NOT NULL DEFAULT 0,
    ADD CONSTRAINT ck_comment_content_version CHECK (
        (current_version = 0 AND content_hash IS NULL) OR
        (current_version > 0 AND content_hash IS NOT NULL AND length(content_hash) = 64)
    );

ALTER TABLE comment_ingestion_jobs
    ADD COLUMN comments_new bigint,
    ADD COLUMN comments_changed bigint,
    ADD COLUMN comments_unchanged bigint,
    ADD CONSTRAINT ck_comment_change_counts CHECK (
        (comments_new IS NULL AND comments_changed IS NULL AND comments_unchanged IS NULL) OR
        (comments_new IS NOT NULL AND comments_changed IS NOT NULL AND comments_unchanged IS NOT NULL
         AND comments_new >= 0 AND comments_changed >= 0 AND comments_unchanged >= 0
         AND comments_new + comments_changed + comments_unchanged = comments_fetched)
    );
ALTER TABLE comment_ingestion_jobs
    ALTER COLUMN comments_new SET DEFAULT 0,
    ALTER COLUMN comments_changed SET DEFAULT 0,
    ALTER COLUMN comments_unchanged SET DEFAULT 0;

CREATE TABLE post_sync_state (
    post_id uuid PRIMARY KEY,
    workspace_id uuid NOT NULL,
    connection_id uuid NOT NULL,
    last_job_id uuid NOT NULL,
    status text NOT NULL CHECK (status IN ('pending','running','retry','completed','failed','cancelled')),
    history_cursor text,
    last_checkpoint_at timestamptz,
    last_success_at timestamptz,
    last_error text,
    updated_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (post_id, workspace_id, connection_id)
        REFERENCES social_posts(id, workspace_id, connection_id) ON DELETE CASCADE
);

-- Seed job-derived state only. Existing comment content is versioned lazily
-- when reobserved; no massive migration rewrite and no fictitious history.
INSERT INTO post_sync_state (post_id,workspace_id,connection_id,last_job_id,status,history_cursor,last_checkpoint_at,last_success_at,last_error,updated_at)
SELECT DISTINCT ON (j.post_id) j.post_id,j.workspace_id,j.connection_id,j.id,j.status,j.next_cursor,
    CASE WHEN j.pages_fetched > 0 THEN j.updated_at END,
    (SELECT max(k.finished_at) FROM comment_ingestion_jobs k WHERE k.post_id=j.post_id AND k.workspace_id=j.workspace_id AND k.connection_id=j.connection_id AND k.status='completed'),
    j.last_error,j.updated_at
FROM comment_ingestion_jobs j
ORDER BY j.post_id,j.created_at DESC,j.id DESC;

CREATE TABLE comment_versions (
    comment_id uuid NOT NULL,
    version bigint NOT NULL CHECK (version > 0),
    workspace_id uuid NOT NULL,
    connection_id uuid NOT NULL,
    post_id uuid NOT NULL,
    content_hash text NOT NULL CHECK (length(content_hash)=64),
    snapshot jsonb NOT NULL,
    observed_at timestamptz NOT NULL,
    PRIMARY KEY (comment_id,version),
    UNIQUE (comment_id,version,workspace_id,connection_id,post_id),
    FOREIGN KEY (comment_id,workspace_id,connection_id,post_id)
        REFERENCES social_comments(id,workspace_id,connection_id,post_id) ON DELETE CASCADE
);

CREATE TABLE outbox_events (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id uuid NOT NULL,
    connection_id uuid NOT NULL,
    post_id uuid NOT NULL,
    comment_id uuid NOT NULL,
    content_version bigint NOT NULL,
    event_type text NOT NULL CHECK (event_type='comment.version_available'),
    created_at timestamptz NOT NULL DEFAULT now(),
    available_at timestamptz NOT NULL DEFAULT now(),
    dispatched_at timestamptz,
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    UNIQUE (comment_id,content_version,event_type),
    FOREIGN KEY (comment_id,content_version,workspace_id,connection_id,post_id)
        REFERENCES comment_versions(comment_id,version,workspace_id,connection_id,post_id) ON DELETE CASCADE
);
CREATE INDEX ix_outbox_pending ON outbox_events(available_at,id) WHERE dispatched_at IS NULL;
CREATE INDEX ix_comments_post_parent_provider ON social_comments(workspace_id,post_id,parent_provider_id)
    WHERE is_demo=false AND parent_provider_id IS NOT NULL;
CREATE INDEX ix_comments_post_timeline ON social_comments(workspace_id,post_id,published_at DESC NULLS LAST,id DESC)
    WHERE is_demo=false;
