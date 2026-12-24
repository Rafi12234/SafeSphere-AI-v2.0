-- SS-039: bounded authentication attempts, no raw email or IP persisted.
CREATE TABLE auth_attempt_buckets (
 bucket_start timestamptz NOT NULL,action text NOT NULL CHECK(action IN ('login','register')),
 key_hash text NOT NULL CHECK(key_hash ~ '^[0-9a-f]{64}$'),attempts integer NOT NULL CHECK(attempts>0),
 PRIMARY KEY(bucket_start,action,key_hash)
);
