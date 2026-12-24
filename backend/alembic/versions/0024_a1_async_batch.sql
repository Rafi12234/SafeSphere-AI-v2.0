-- SS-016 separately approved asynchronous historical provider transport.
CREATE TABLE ai_a1_async_batch_approvals (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 approval_id uuid NOT NULL REFERENCES ai_a1_model_approvals(id),
 price_id uuid NOT NULL REFERENCES ai_price_catalog(id),
 transfer_id uuid NOT NULL REFERENCES ai_text_transfer_approvals(id),
 evaluation_artifact_hash text NOT NULL CHECK(evaluation_artifact_hash ~ '^[0-9a-f]{64}$'),
 max_items integer NOT NULL CHECK(max_items BETWEEN 2 AND 100),
 approved_at timestamptz NOT NULL,
 expires_at timestamptz NOT NULL CHECK(expires_at>approved_at),
 revoked_at timestamptz
);
CREATE TRIGGER guard_a1_async_approval BEFORE UPDATE ON ai_a1_async_batch_approvals
 FOR EACH ROW EXECUTE FUNCTION safesphere_ai_approval_immutable();
CREATE TABLE ai_async_batches (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 job_id uuid NOT NULL,batch_id uuid NOT NULL,
 workspace_id uuid NOT NULL,connection_id uuid NOT NULL,post_id uuid NOT NULL,
 approval_id uuid NOT NULL REFERENCES ai_a1_async_batch_approvals(id),
 status text NOT NULL CHECK(status IN ('uploading','uploaded','creating','submitted','review','cleanup','done')),
 input_hash text NOT NULL CHECK(input_hash ~ '^[0-9a-f]{64}$'),
 item_count integer NOT NULL CHECK(item_count BETWEEN 2 AND 100),
 input_file_id text UNIQUE,provider_batch_id text UNIQUE,output_file_id text,error_file_id text,
 provider_status text,cancel_requested_at timestamptz,
 poll_owner text,poll_until timestamptz,next_poll_at timestamptz NOT NULL DEFAULT now(),
 created_at timestamptz NOT NULL DEFAULT now(),updated_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(id,job_id,batch_id,workspace_id,connection_id,post_id),
 FOREIGN KEY(job_id,workspace_id,connection_id,post_id) REFERENCES analysis_runs(job_id,workspace_id,connection_id,post_id),
 FOREIGN KEY(batch_id,job_id) REFERENCES analysis_batches(id,job_id)
);
CREATE UNIQUE INDEX uq_async_open_page ON ai_async_batches(batch_id) WHERE status NOT IN ('done','cleanup');
CREATE INDEX ix_async_due ON ai_async_batches(next_poll_at,id) WHERE status IN ('submitted','cleanup');
CREATE TABLE ai_async_batch_items (
 group_id uuid NOT NULL,reservation_id uuid NOT NULL UNIQUE,
 job_id uuid NOT NULL,batch_id uuid NOT NULL,workspace_id uuid NOT NULL,connection_id uuid NOT NULL,post_id uuid NOT NULL,
 status text NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','completed','failed','stale','retry','ambiguous')),
 PRIMARY KEY(group_id,reservation_id),
 FOREIGN KEY(group_id,job_id,batch_id,workspace_id,connection_id,post_id)
 REFERENCES ai_async_batches(id,job_id,batch_id,workspace_id,connection_id,post_id),
 FOREIGN KEY(reservation_id,job_id,batch_id,workspace_id,connection_id,post_id)
 REFERENCES ai_cost_reservations(id,job_id,batch_id,workspace_id,connection_id,post_id)
);
