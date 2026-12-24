CREATE OR REPLACE FUNCTION ss_post_statistics_delta() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='UPDATE' AND (OLD.post_id,OLD.workspace_id,OLD.connection_id,OLD.content_type,OLD.source_status,OLD.current_version>0,OLD.is_demo)
 IS NOT DISTINCT FROM (NEW.post_id,NEW.workspace_id,NEW.connection_id,NEW.content_type,NEW.source_status,NEW.current_version>0,NEW.is_demo) THEN
  IF NOT NEW.is_demo AND OLD.current_version IS DISTINCT FROM NEW.current_version THEN
   UPDATE post_statistics SET updated_at=now()
   WHERE post_id=NEW.post_id AND content_type=NEW.content_type AND source_status=NEW.source_status AND versioned=(NEW.current_version>0);
  END IF;
  RETURN NEW;
 END IF;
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
