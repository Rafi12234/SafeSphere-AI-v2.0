-- SS-042 explicitly authorized post subscriptions and minimized signed events.
CREATE TABLE post_webhook_subscriptions (
 post_id uuid PRIMARY KEY,
 workspace_id uuid NOT NULL,
 connection_id uuid NOT NULL,
 enabled boolean NOT NULL DEFAULT false,
 updated_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(post_id,workspace_id,connection_id) REFERENCES social_posts(id,workspace_id,connection_id) ON DELETE CASCADE
);
CREATE INDEX ix_webhook_subscriptions_connection ON post_webhook_subscriptions(connection_id,post_id) WHERE enabled;
CREATE TABLE webhook_events (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 workspace_id uuid NOT NULL,
 connection_id uuid NOT NULL,
 post_id uuid NOT NULL,
 event_key text NOT NULL CHECK(length(event_key)=64),
 provider_comment_id text NOT NULL CHECK(length(provider_comment_id) BETWEEN 1 AND 128),
 verb text NOT NULL CHECK(verb IN ('add','edit','remove')),
 provider_time bigint NOT NULL CHECK(provider_time>=0),
 status text NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','running','retry','completed','review','cancelled','failed')),
 available_at timestamptz NOT NULL DEFAULT now(),
 received_at timestamptz NOT NULL DEFAULT now(),
 lease_until timestamptz,
 lease_owner text,
 attempts integer NOT NULL DEFAULT 0 CHECK(attempts>=0),
 last_error text,
 finished_at timestamptz,
 UNIQUE(connection_id,event_key),
 FOREIGN KEY(post_id,workspace_id,connection_id) REFERENCES social_posts(id,workspace_id,connection_id) ON DELETE CASCADE
);
CREATE INDEX ix_webhook_events_due ON webhook_events(available_at,id) WHERE status IN ('pending','retry','running');
CREATE UNIQUE INDEX uq_webhook_running_post ON webhook_events(post_id) WHERE status='running';
CREATE INDEX ix_webhook_events_scope ON webhook_events(workspace_id,connection_id,post_id);
