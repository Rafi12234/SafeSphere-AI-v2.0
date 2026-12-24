-- SS-037: minimal redacted operational metrics, not a new scheduler.
CREATE TABLE ops_worker_heartbeats (
 instance_id uuid PRIMARY KEY,worker text NOT NULL CHECK(length(worker) BETWEEN 1 AND 48),
 state text NOT NULL CHECK(state IN ('healthy','error')),updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_ops_heartbeat_age ON ops_worker_heartbeats(updated_at);
CREATE TABLE ops_health_samples (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),sampled_at timestamptz NOT NULL DEFAULT now(),
 payload jsonb NOT NULL CHECK(jsonb_typeof(payload)='object' AND octet_length(payload::text)<=16000)
);
CREATE INDEX ix_ops_sample_time ON ops_health_samples(sampled_at);
