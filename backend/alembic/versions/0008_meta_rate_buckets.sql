-- SS-006: one shared app and authorized Page pacing/cooldown ledger.
-- Keys are hashes, not tokens, names, URLs or raw provider headers.
CREATE TABLE meta_rate_buckets (
    bucket_key text PRIMARY KEY CHECK (length(bucket_key)=64),
    scope text NOT NULL CHECK (scope IN ('app','page','credential')),
    next_allowed_at timestamptz NOT NULL DEFAULT now(),
    cooldown_until timestamptz NOT NULL DEFAULT now(),
    usage_percent integer CHECK (usage_percent BETWEEN 0 AND 1000),
    usage_observed_at timestamptz,
    granted_count bigint NOT NULL DEFAULT 0 CHECK (granted_count>=0),
    deferred_count bigint NOT NULL DEFAULT 0 CHECK (deferred_count>=0),
    throttled_count bigint NOT NULL DEFAULT 0 CHECK (throttled_count>=0),
    updated_at timestamptz NOT NULL DEFAULT now()
);
