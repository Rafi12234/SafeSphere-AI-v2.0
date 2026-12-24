-- SS-048: transactional current statistics. Delimiter -- statement separates SQL commands.
CREATE TABLE post_statistics (
 post_id uuid NOT NULL, workspace_id uuid NOT NULL, connection_id uuid NOT NULL,
 content_type text NOT NULL, source_status text NOT NULL, versioned boolean NOT NULL,
 total bigint NOT NULL CHECK(total>=0), updated_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(post_id,content_type,source_status,versioned),
 FOREIGN KEY(post_id,workspace_id,connection_id) REFERENCES social_posts(id,workspace_id,connection_id) ON DELETE CASCADE
);
-- statement
INSERT INTO post_statistics(post_id,workspace_id,connection_id,content_type,source_status,versioned,total)
SELECT post_id,workspace_id,connection_id,content_type,source_status,current_version>0,count(*)
FROM social_comments WHERE NOT is_demo GROUP BY 1,2,3,4,5,6;
-- statement
CREATE FUNCTION ss_post_statistics_delta() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='UPDATE' AND (OLD.post_id,OLD.workspace_id,OLD.connection_id,OLD.content_type,OLD.source_status,OLD.current_version>0,OLD.is_demo)
 IS NOT DISTINCT FROM (NEW.post_id,NEW.workspace_id,NEW.connection_id,NEW.content_type,NEW.source_status,NEW.current_version>0,NEW.is_demo) THEN RETURN NEW; END IF;
 IF TG_OP IN ('UPDATE','DELETE') AND NOT OLD.is_demo THEN
  UPDATE post_statistics SET total=total-1,updated_at=now()
  WHERE post_id=OLD.post_id AND workspace_id=OLD.workspace_id AND connection_id=OLD.connection_id
    AND content_type=OLD.content_type AND source_status=OLD.source_status AND versioned=(OLD.current_version>0);
 END IF;
 IF TG_OP IN ('UPDATE','INSERT') AND NOT NEW.is_demo THEN
  INSERT INTO post_statistics(post_id,workspace_id,connection_id,content_type,source_status,versioned,total)
  VALUES(NEW.post_id,NEW.workspace_id,NEW.connection_id,NEW.content_type,NEW.source_status,NEW.current_version>0,1)
  ON CONFLICT(post_id,content_type,source_status,versioned) DO UPDATE SET total=post_statistics.total+1,updated_at=now();
 END IF;
 RETURN NULL;
END $$;
-- statement
CREATE TRIGGER ss_post_statistics_delta AFTER INSERT OR UPDATE OR DELETE ON social_comments
FOR EACH ROW EXECUTE FUNCTION ss_post_statistics_delta();
-- statement
ALTER TABLE analysis_run_current ADD COLUMN is_current boolean NOT NULL DEFAULT false;
-- statement
UPDATE analysis_run_current r SET is_current=(c.current_version=r.content_version AND c.source_status='available')
FROM social_comments c WHERE c.id=r.comment_id;
-- statement
CREATE TABLE analysis_run_statistics (
 job_id uuid NOT NULL REFERENCES analysis_runs(job_id) ON DELETE CASCADE,
 outcome text NOT NULL CHECK(outcome IN ('pending','analyzed','reused','partial','failed','unavailable','stale')),
 total bigint NOT NULL CHECK(total>=0), updated_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(job_id,outcome)
);
-- statement
INSERT INTO analysis_run_statistics(job_id,outcome,total)
SELECT job_id,CASE WHEN is_current THEN outcome ELSE 'stale' END,count(*) FROM analysis_run_current GROUP BY 1,2;
-- statement
CREATE FUNCTION ss_run_current_flag() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 SELECT (c.current_version=NEW.content_version AND c.source_status='available') INTO NEW.is_current
 FROM social_comments c WHERE c.id=NEW.comment_id AND c.workspace_id=NEW.workspace_id AND c.connection_id=NEW.connection_id AND c.post_id=NEW.post_id;
 NEW.is_current=coalesce(NEW.is_current,false);
 RETURN NEW;
END $$;
-- statement
CREATE TRIGGER ss_run_current_flag BEFORE INSERT OR UPDATE ON analysis_run_current
FOR EACH ROW EXECUTE FUNCTION ss_run_current_flag();
-- statement
CREATE INDEX ix_run_current_comment ON analysis_run_current(comment_id);
-- statement
CREATE FUNCTION ss_run_source_changed() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF OLD.current_version IS DISTINCT FROM NEW.current_version OR OLD.source_status IS DISTINCT FROM NEW.source_status THEN
  UPDATE analysis_run_current SET is_current=(content_version=NEW.current_version AND NEW.source_status='available')
  WHERE comment_id=NEW.id AND is_current IS DISTINCT FROM (content_version=NEW.current_version AND NEW.source_status='available');
 END IF;
 RETURN NEW;
END $$;
-- statement
CREATE TRIGGER ss_run_source_changed AFTER UPDATE OF current_version,source_status ON social_comments
FOR EACH ROW EXECUTE FUNCTION ss_run_source_changed();
-- statement
CREATE FUNCTION ss_run_statistics_delta() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE old_bucket text; new_bucket text;
BEGIN
 IF TG_OP IN ('UPDATE','DELETE') THEN old_bucket=CASE WHEN OLD.is_current THEN OLD.outcome ELSE 'stale' END; END IF;
 IF TG_OP IN ('UPDATE','INSERT') THEN new_bucket=CASE WHEN NEW.is_current THEN NEW.outcome ELSE 'stale' END; END IF;
 IF TG_OP='UPDATE' AND OLD.job_id=NEW.job_id AND old_bucket=new_bucket THEN RETURN NEW; END IF;
 IF old_bucket IS NOT NULL THEN UPDATE analysis_run_statistics SET total=total-1,updated_at=now() WHERE job_id=OLD.job_id AND outcome=old_bucket; END IF;
 IF new_bucket IS NOT NULL THEN
  INSERT INTO analysis_run_statistics(job_id,outcome,total) VALUES(NEW.job_id,new_bucket,1)
  ON CONFLICT(job_id,outcome) DO UPDATE SET total=analysis_run_statistics.total+1,updated_at=now();
 END IF;
 RETURN NULL;
END $$;
-- statement
CREATE TRIGGER ss_run_statistics_delta AFTER INSERT OR UPDATE OR DELETE ON analysis_run_current
FOR EACH ROW EXECUTE FUNCTION ss_run_statistics_delta();
-- statement
ALTER TABLE analysis_runs ADD COLUMN history_closed bigint NOT NULL DEFAULT 0 CHECK(history_closed>=0),
 ADD COLUMN fresh_closed bigint NOT NULL DEFAULT 0 CHECK(fresh_closed>=0);
-- statement
UPDATE analysis_runs r SET history_closed=(SELECT count(*) FROM analysis_batches b WHERE b.job_id=r.job_id AND b.lane='history' AND b.status='closed'),
 fresh_closed=(SELECT count(*) FROM analysis_batches b WHERE b.job_id=r.job_id AND b.lane='fresh' AND b.status='closed');
-- statement
CREATE FUNCTION ss_batch_closed_delta() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='UPDATE' AND OLD.status=NEW.status AND OLD.lane=NEW.lane AND OLD.job_id=NEW.job_id THEN RETURN NEW; END IF;
 IF TG_OP IN ('UPDATE','DELETE') AND OLD.status='closed' THEN
  UPDATE analysis_runs SET history_closed=history_closed-(OLD.lane='history')::int,fresh_closed=fresh_closed-(OLD.lane='fresh')::int WHERE job_id=OLD.job_id;
 END IF;
 IF TG_OP IN ('UPDATE','INSERT') AND NEW.status='closed' THEN
  UPDATE analysis_runs SET history_closed=history_closed+(NEW.lane='history')::int,fresh_closed=fresh_closed+(NEW.lane='fresh')::int WHERE job_id=NEW.job_id;
 END IF;
 RETURN NULL;
END $$;
-- statement
CREATE TRIGGER ss_batch_closed_delta AFTER INSERT OR UPDATE OR DELETE ON analysis_batches
FOR EACH ROW EXECUTE FUNCTION ss_batch_closed_delta();
-- statement
CREATE INDEX ix_analysis_runs_post_recent ON analysis_runs(workspace_id,connection_id,post_id,created_at DESC,job_id DESC) WHERE profile='real';
