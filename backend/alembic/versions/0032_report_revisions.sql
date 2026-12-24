-- SS-032: immutable base-version report revision threads and exact proposal queue.
ALTER TABLE report_versions ADD CONSTRAINT uq_report_real_scope UNIQUE(id,workspace_id,connection_id,case_id);
CREATE TABLE report_revision_threads (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),workspace_id uuid NOT NULL,connection_id uuid NOT NULL,case_id uuid NOT NULL,
 base_report_id uuid NOT NULL,base_manifest_hash text NOT NULL CHECK(base_manifest_hash ~ '^[0-9a-f]{64}$'),
 actor_user_id uuid NOT NULL REFERENCES users(id),request_id uuid NOT NULL,case_revision bigint NOT NULL CHECK(case_revision>0),
 revision bigint NOT NULL DEFAULT 1 CHECK(revision>0),state text NOT NULL DEFAULT 'open' CHECK(state IN ('open','proposed','queued','expired')),
 proposal jsonb CHECK(octet_length(proposal::text)<=20000),proposal_hash text CHECK(proposal_hash ~ '^[0-9a-f]{64}$'),
 job_id uuid UNIQUE,retention_until timestamptz NOT NULL,created_at timestamptz NOT NULL DEFAULT now(),updated_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(base_report_id,workspace_id,connection_id,case_id) REFERENCES report_versions(id,workspace_id,connection_id,case_id),
 FOREIGN KEY(job_id,workspace_id,connection_id,case_id) REFERENCES a4_report_jobs(id,workspace_id,connection_id,case_id),
 UNIQUE(workspace_id,connection_id,actor_user_id,request_id),
 CHECK((proposal IS NULL)=(proposal_hash IS NULL)),CHECK(state<>'queued' OR job_id IS NOT NULL)
);
CREATE INDEX ix_revision_report ON report_revision_threads(workspace_id,connection_id,base_report_id,actor_user_id,created_at DESC);
CREATE TABLE report_revision_messages (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),thread_id uuid NOT NULL REFERENCES report_revision_threads(id),
 request_id uuid NOT NULL,request_hash text NOT NULL CHECK(request_hash ~ '^[0-9a-f]{64}$'),position integer NOT NULL CHECK(position BETWEEN 1 AND 10),
 source text NOT NULL CHECK(source IN ('web','telegram','a5')),source_ref uuid,
 body text NOT NULL CHECK(length(body) BETWEEN 1 AND 1200),created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(thread_id,request_id),UNIQUE(thread_id,position),UNIQUE(thread_id,source,source_ref)
);
