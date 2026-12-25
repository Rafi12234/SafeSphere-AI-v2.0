-- Per-project scheduler state. Never store API keys; only a one-way fingerprint.
CREATE TABLE gemini_project_quota (
 project_id text PRIMARY KEY
   CHECK(project_id ~ '^[a-z][a-z0-9-]{4,28}[a-z0-9]$'),
 key_fingerprint text NOT NULL CHECK(key_fingerprint ~ '^[0-9a-f]{64}$'),
 last_started_at timestamptz,
 cooldown_until timestamptz,
 active_reservation_id uuid REFERENCES ai_cost_reservations(id) ON DELETE SET NULL,
 disabled_reason text CHECK(disabled_reason IS NULL OR length(disabled_reason)<=160),
 updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX uq_gemini_project_active_reservation
 ON gemini_project_quota(active_reservation_id)
 WHERE active_reservation_id IS NOT NULL;
CREATE INDEX ix_gemini_project_available
 ON gemini_project_quota(cooldown_until,last_started_at)
 WHERE active_reservation_id IS NULL AND disabled_reason IS NULL;
