-- SS-016 independently reviewed online microbatch and actual shared usage.
CREATE TABLE ai_a1_microbatch_approvals (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 approval_id uuid NOT NULL REFERENCES ai_a1_model_approvals(id),
 batch_prompt_key text NOT NULL CHECK(batch_prompt_key ~ '^[0-9a-f]{64}$'),
 evaluation_artifact_hash text NOT NULL CHECK(evaluation_artifact_hash ~ '^[0-9a-f]{64}$'),
 max_items integer NOT NULL CHECK(max_items BETWEEN 2 AND 25),
 max_input_tokens integer NOT NULL CHECK(max_input_tokens BETWEEN 4096 AND 131072),
 max_output_tokens integer NOT NULL CHECK(max_output_tokens BETWEEN 512 AND 32768),
 approved_at timestamptz NOT NULL,
 expires_at timestamptz NOT NULL CHECK(expires_at>approved_at),
 revoked_at timestamptz
);
CREATE TRIGGER guard_a1_microbatch_approval BEFORE UPDATE ON ai_a1_microbatch_approvals
 FOR EACH ROW EXECUTE FUNCTION safesphere_ai_approval_immutable();
CREATE TABLE ai_microbatch_calls (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 job_id uuid NOT NULL,
 batch_id uuid NOT NULL,
 workspace_id uuid NOT NULL,
 connection_id uuid NOT NULL,
 post_id uuid NOT NULL,
 approval_id uuid NOT NULL REFERENCES ai_a1_microbatch_approvals(id),
 body_hash text NOT NULL CHECK(body_hash ~ '^[0-9a-f]{64}$'),
 item_count integer NOT NULL CHECK(item_count BETWEEN 2 AND 25),
 status text NOT NULL CHECK(status IN ('submitted','ambiguous','settled')),
 provider_request_id text UNIQUE,
 actual_units jsonb,
 allocation_method text NOT NULL DEFAULT 'equal_integer_largest_remainder_v1',
 created_at timestamptz NOT NULL DEFAULT now(),
 finished_at timestamptz,
 UNIQUE(id,job_id,batch_id,workspace_id,connection_id,post_id),
 FOREIGN KEY(job_id,workspace_id,connection_id,post_id) REFERENCES analysis_runs(job_id,workspace_id,connection_id,post_id),
 FOREIGN KEY(batch_id,job_id) REFERENCES analysis_batches(id,job_id),
 CHECK((status='settled')=(provider_request_id IS NOT NULL AND actual_units IS NOT NULL))
);
ALTER TABLE ai_cost_reservations ADD CONSTRAINT uq_cost_reservation_shared_scope
 UNIQUE(id,job_id,batch_id,workspace_id,connection_id,post_id);
CREATE TABLE ai_microbatch_items (
 call_id uuid NOT NULL,
 reservation_id uuid NOT NULL UNIQUE,
 job_id uuid NOT NULL,
 batch_id uuid NOT NULL,
 workspace_id uuid NOT NULL,
 connection_id uuid NOT NULL,
 post_id uuid NOT NULL,
 ordinal integer NOT NULL CHECK(ordinal BETWEEN 0 AND 24),
 PRIMARY KEY(call_id,ordinal),
 UNIQUE(call_id,reservation_id),
 FOREIGN KEY(call_id,job_id,batch_id,workspace_id,connection_id,post_id)
 REFERENCES ai_microbatch_calls(id,job_id,batch_id,workspace_id,connection_id,post_id),
 FOREIGN KEY(reservation_id,job_id,batch_id,workspace_id,connection_id,post_id)
 REFERENCES ai_cost_reservations(id,job_id,batch_id,workspace_id,connection_id,post_id)
);
ALTER TABLE ai_cost_events ADD COLUMN shared_call_id uuid;
ALTER TABLE ai_cost_events ADD CONSTRAINT fk_cost_shared_item
 FOREIGN KEY(shared_call_id,reservation_id) REFERENCES ai_microbatch_items(call_id,reservation_id);
CREATE INDEX ix_microbatch_unresolved ON ai_microbatch_calls(workspace_id,status,created_at) WHERE status<>'settled';
