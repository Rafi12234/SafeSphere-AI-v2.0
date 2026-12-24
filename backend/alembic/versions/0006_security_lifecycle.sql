-- SS-010: server-side session revocation and explicit retention policy.
CREATE TABLE auth_sessions (
    id uuid PRIMARY KEY,
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_auth_sessions_user ON auth_sessions(user_id,expires_at);
ALTER TABLE social_connections ADD COLUMN retention_days integer CHECK (retention_days BETWEEN 1 AND 365);
CREATE TABLE data_deletion_requests (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id uuid NOT NULL,
    connection_id uuid NOT NULL,
    requested_by uuid REFERENCES users(id) ON DELETE SET NULL,
    status text NOT NULL DEFAULT 'pending_review' CHECK (status IN ('pending_review','completed','blocked')),
    created_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz,
    FOREIGN KEY (connection_id,workspace_id) REFERENCES social_connections(id,workspace_id) ON DELETE CASCADE
);
CREATE UNIQUE INDEX uq_deletion_pending ON data_deletion_requests(connection_id) WHERE status='pending_review';
