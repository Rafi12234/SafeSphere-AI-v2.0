-- SS-009: scoped timeline index for media-type filters.
-- For large installations, plan index creation in a measured maintenance window.
CREATE INDEX ix_comments_post_type_timeline
    ON social_comments(workspace_id,post_id,content_type,published_at DESC NULLS LAST,id DESC)
    WHERE is_demo=false;
