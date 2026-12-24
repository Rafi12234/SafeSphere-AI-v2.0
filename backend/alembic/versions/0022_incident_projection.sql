-- SS-020 scoped real incident candidates; separate from fictional scans.
CREATE TABLE ai_incident_groups (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 workspace_id uuid NOT NULL,
 connection_id uuid NOT NULL,
 group_key text NOT NULL CHECK(group_key ~ '^[0-9a-f]{64}$'),
 category text NOT NULL CHECK(length(category) BETWEEN 1 AND 64),
 identity_kind text NOT NULL CHECK(identity_kind IN ('scoped_provider_author','single_comment')),
 window_start date NOT NULL,
 current_count bigint NOT NULL DEFAULT 0 CHECK(current_count>=0),
 review_state text NOT NULL DEFAULT 'candidate' CHECK(review_state IN ('candidate','triage','under_review','confirmed','dismissed','needs_context','resolved','reopened')),
 review_version bigint NOT NULL DEFAULT 1 CHECK(review_version>0),
 updated_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(workspace_id,connection_id,group_key),
 UNIQUE(id,workspace_id,connection_id),
 FOREIGN KEY(connection_id,workspace_id) REFERENCES social_connections(id,workspace_id) ON DELETE CASCADE
);
CREATE INDEX ix_incident_group_page ON ai_incident_groups(workspace_id,connection_id,id) WHERE current_count>0;
CREATE TABLE ai_incident_members (
 comment_id uuid PRIMARY KEY,
 group_id uuid NOT NULL,
 workspace_id uuid NOT NULL,
 connection_id uuid NOT NULL,
 post_id uuid NOT NULL,
 job_id uuid NOT NULL,
 content_version bigint NOT NULL,
 result_id uuid NOT NULL,
 stage text NOT NULL,
 severity_rank integer NOT NULL CHECK(severity_rank BETWEEN 0 AND 4),
 partial boolean NOT NULL,
 observed_at timestamptz NOT NULL,
 recheck_due_at timestamptz NOT NULL DEFAULT now()+interval '5 minutes',
 FOREIGN KEY(group_id,workspace_id,connection_id) REFERENCES ai_incident_groups(id,workspace_id,connection_id) ON DELETE CASCADE,
 FOREIGN KEY(job_id,workspace_id,connection_id,post_id) REFERENCES analysis_runs(job_id,workspace_id,connection_id,post_id) ON DELETE CASCADE,
 FOREIGN KEY(result_id,workspace_id,connection_id,post_id,comment_id,content_version,stage)
 REFERENCES ai_stage_results(id,workspace_id,connection_id,post_id,comment_id,content_version,stage) ON DELETE CASCADE
);
CREATE INDEX ix_incident_members_page ON ai_incident_members(group_id,comment_id);
CREATE INDEX ix_incident_members_severity ON ai_incident_members(group_id,severity_rank DESC);
CREATE INDEX ix_incident_members_recheck ON ai_incident_members(recheck_due_at,comment_id);
CREATE TABLE ai_incident_queue (
 comment_id uuid PRIMARY KEY,
 workspace_id uuid NOT NULL,
 connection_id uuid NOT NULL,
 post_id uuid NOT NULL,
 available_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(comment_id,workspace_id,connection_id,post_id) REFERENCES social_comments(id,workspace_id,connection_id,post_id) ON DELETE CASCADE
);
CREATE INDEX ix_incident_queue_due ON ai_incident_queue(available_at,comment_id);
CREATE TABLE ai_incident_reviews (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 group_id uuid NOT NULL,
 workspace_id uuid NOT NULL,
 connection_id uuid NOT NULL,
 actor_user_id uuid NOT NULL REFERENCES users(id),
 expected_version bigint NOT NULL,
 previous_state text NOT NULL,
 new_state text NOT NULL,
 reason text NOT NULL CHECK(length(reason) BETWEEN 1 AND 1000),
 created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(group_id,expected_version),
 FOREIGN KEY(group_id,workspace_id,connection_id) REFERENCES ai_incident_groups(id,workspace_id,connection_id) ON DELETE CASCADE
);
CREATE FUNCTION ss_incident_enqueue() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='UPDATE' AND (OLD.content_version,OLD.owner_batch_id,OLD.outcome,OLD.is_current)
 IS NOT DISTINCT FROM (NEW.content_version,NEW.owner_batch_id,NEW.outcome,NEW.is_current) THEN RETURN NEW; END IF;
 IF EXISTS(SELECT 1 FROM analysis_runs r WHERE r.job_id=NEW.job_id AND r.profile='real') THEN
   INSERT INTO ai_incident_queue(comment_id,workspace_id,connection_id,post_id)
   VALUES(NEW.comment_id,NEW.workspace_id,NEW.connection_id,NEW.post_id)
   ON CONFLICT(comment_id) DO UPDATE SET available_at=now();
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER ss_incident_enqueue AFTER INSERT OR UPDATE ON analysis_run_current
 FOR EACH ROW EXECUTE FUNCTION ss_incident_enqueue();
CREATE FUNCTION ss_incident_count() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='UPDATE' AND (OLD.group_id,OLD.result_id,OLD.content_version,OLD.job_id,OLD.severity_rank,OLD.partial)
 IS NOT DISTINCT FROM (NEW.group_id,NEW.result_id,NEW.content_version,NEW.job_id,NEW.severity_rank,NEW.partial) THEN RETURN NEW; END IF;
 IF TG_OP IN ('DELETE','UPDATE') THEN
   UPDATE ai_incident_groups SET current_count=current_count-1,review_version=review_version+1,
       review_state=CASE WHEN review_state IN ('confirmed','dismissed','resolved') THEN 'reopened' ELSE review_state END,updated_at=now()
   WHERE id=OLD.group_id;
 END IF;
 IF TG_OP IN ('INSERT','UPDATE') THEN
   UPDATE ai_incident_groups SET current_count=current_count+1,review_version=review_version+1,
       review_state=CASE WHEN review_state IN ('confirmed','dismissed','resolved') THEN 'reopened' ELSE review_state END,updated_at=now()
   WHERE id=NEW.group_id;
 END IF;
 RETURN NULL;
END $$;
CREATE TRIGGER ss_incident_count AFTER INSERT OR UPDATE OR DELETE ON ai_incident_members
 FOR EACH ROW EXECUTE FUNCTION ss_incident_count();
