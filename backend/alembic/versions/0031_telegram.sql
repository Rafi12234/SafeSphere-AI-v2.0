-- SS-030: Telegram-only verified private account binding and durable inbox/outbox.
CREATE TABLE telegram_pairings (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),bot_id bigint NOT NULL,workspace_id uuid NOT NULL REFERENCES workspaces(id),
 actor_user_id uuid NOT NULL REFERENCES users(id),token_hash text UNIQUE CHECK(token_hash ~ '^[0-9a-f]{64}$'),
 candidate_chat_id bigint,attempts integer NOT NULL DEFAULT 0 CHECK(attempts BETWEEN 0 AND 5),
 state text NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','claimed','confirmed','cancelled')),
 expires_at timestamptz NOT NULL,created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_telegram_pair_actor ON telegram_pairings(workspace_id,actor_user_id,created_at DESC);
CREATE TABLE telegram_links (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),bot_id bigint NOT NULL,chat_id bigint NOT NULL CHECK(chat_id>0),
 workspace_id uuid NOT NULL REFERENCES workspaces(id),actor_user_id uuid NOT NULL REFERENCES users(id),
 notifications boolean NOT NULL DEFAULT false,revoked_at timestamptz,created_at timestamptz NOT NULL DEFAULT now(),
 notice_cursor timestamptz NOT NULL DEFAULT now(),next_notice_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(id,workspace_id,actor_user_id)
);
CREATE UNIQUE INDEX uq_telegram_active_chat ON telegram_links(bot_id,chat_id) WHERE revoked_at IS NULL;
CREATE UNIQUE INDEX uq_telegram_active_actor ON telegram_links(bot_id,workspace_id,actor_user_id) WHERE revoked_at IS NULL;
CREATE INDEX ix_telegram_notify_due ON telegram_links(next_notice_at,id) WHERE notifications AND revoked_at IS NULL;
CREATE TABLE telegram_inbox (
 bot_id bigint NOT NULL,update_id bigint NOT NULL CHECK(update_id>=0),chat_id bigint NOT NULL CHECK(chat_id>0),
 kind text NOT NULL CHECK(kind IN ('pair','help','status','cases','report','revise','unlink','optout')),
 content text CHECK(length(content)<=1200),link_id uuid REFERENCES telegram_links(id),
 status text NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','done','ignored')),created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(bot_id,update_id)
);
CREATE INDEX ix_telegram_inbox_due ON telegram_inbox(bot_id,created_at,update_id) WHERE status='pending';
CREATE INDEX ix_telegram_inbox_rate ON telegram_inbox(bot_id,chat_id,created_at DESC);
CREATE TABLE telegram_feedback (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),link_id uuid NOT NULL,workspace_id uuid NOT NULL,actor_user_id uuid NOT NULL,
 connection_id uuid NOT NULL,bot_id bigint NOT NULL,update_id bigint NOT NULL,body text NOT NULL CHECK(length(body) BETWEEN 1 AND 1200),
 retention_until timestamptz NOT NULL,created_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(link_id,workspace_id,actor_user_id) REFERENCES telegram_links(id,workspace_id,actor_user_id),
 FOREIGN KEY(connection_id,workspace_id) REFERENCES social_connections(id,workspace_id),
 UNIQUE(bot_id,update_id)
);
CREATE INDEX ix_telegram_feedback_actor ON telegram_feedback(workspace_id,connection_id,actor_user_id,created_at DESC);
CREATE TABLE telegram_outbox (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),bot_id bigint NOT NULL,chat_id bigint NOT NULL CHECK(chat_id>0),
 link_id uuid REFERENCES telegram_links(id),pairing_id uuid REFERENCES telegram_pairings(id),
 kind text NOT NULL CHECK(kind IN ('pair','help','status','cases','report','revise','optout','notice')),
 event_key text NOT NULL UNIQUE, status text NOT NULL DEFAULT 'pending'
 CHECK(status IN ('pending','submitted','sent','failed','ambiguous','cancelled')),
 attempts integer NOT NULL DEFAULT 0 CHECK(attempts BETWEEN 0 AND 3),message_id bigint,error_code text,
 lease_owner text,lease_until timestamptz,available_at timestamptz NOT NULL DEFAULT now(),created_at timestamptz NOT NULL DEFAULT now(),
 CHECK((lease_owner IS NULL)=(lease_until IS NULL)),
 CHECK((kind='pair' AND pairing_id IS NOT NULL AND link_id IS NULL) OR (kind<>'pair' AND pairing_id IS NULL AND link_id IS NOT NULL))
);
CREATE INDEX ix_telegram_outbox_due ON telegram_outbox(bot_id,available_at,id) WHERE status IN ('pending','submitted');
CREATE INDEX ix_telegram_notice_reports ON report_versions(workspace_id,connection_id,created_at) WHERE connection_id IS NOT NULL;
CREATE INDEX ix_telegram_notice_incidents ON ai_incident_groups(workspace_id,connection_id,updated_at);
