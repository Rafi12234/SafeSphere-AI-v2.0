-- SS-043: scoped optional metadata cache and human-supplied URL provenance.
ALTER TABLE social_authors
 ADD COLUMN profile_checked_at timestamptz,
 ADD COLUMN profile_expires_at timestamptz,
 ADD COLUMN profile_status text NOT NULL DEFAULT 'not_requested'
     CHECK (profile_status IN ('not_requested','checking','available','unavailable','retry')),
 ADD COLUMN manual_profile_url text,
 ADD COLUMN manual_profile_recorded_by uuid REFERENCES users(id) ON DELETE SET NULL,
 ADD COLUMN manual_profile_recorded_at timestamptz,
 ADD CONSTRAINT ck_manual_author_profile CHECK (
   (manual_profile_url IS NULL AND manual_profile_recorded_at IS NULL) OR
   (manual_profile_url IS NOT NULL AND manual_profile_recorded_at IS NOT NULL)
 );
