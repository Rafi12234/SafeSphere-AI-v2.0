-- No seeded authorizations or model results.
CREATE TABLE gemini_free_run_consents (
 job_id uuid PRIMARY KEY REFERENCES analysis_runs(job_id) ON DELETE CASCADE,
 actor_user_id uuid NOT NULL REFERENCES users(id),created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE gemini_free_run_inputs (
 job_id uuid NOT NULL REFERENCES gemini_free_run_consents(job_id) ON DELETE CASCADE,
 comment_id uuid NOT NULL,content_version bigint NOT NULL,
 workspace_id uuid NOT NULL,connection_id uuid NOT NULL,post_id uuid NOT NULL,
 media_sha256 text CHECK(media_sha256 IS NULL OR media_sha256 ~ '^[0-9a-f]{64}$'),
 PRIMARY KEY(job_id,comment_id),
 FOREIGN KEY(job_id,workspace_id,connection_id,post_id) REFERENCES analysis_runs(job_id,workspace_id,connection_id,post_id) ON DELETE CASCADE,
 FOREIGN KEY(comment_id,content_version,workspace_id,connection_id,post_id)
 REFERENCES comment_versions(comment_id,version,workspace_id,connection_id,post_id) ON DELETE CASCADE
);
