-- SS-016 explicitly reviewed stronger-model route, pinned per real run.
CREATE TABLE ai_a1_escalation_approvals (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 primary_approval_id uuid NOT NULL REFERENCES ai_a1_model_approvals(id),
 stronger_approval_id uuid NOT NULL REFERENCES ai_a1_model_approvals(id),
 evaluation_artifact_hash text NOT NULL CHECK(evaluation_artifact_hash ~ '^[0-9a-f]{64}$'),
 approved_at timestamptz NOT NULL,
 expires_at timestamptz NOT NULL CHECK(expires_at>approved_at),
 revoked_at timestamptz,
 CHECK(primary_approval_id<>stronger_approval_id)
);
CREATE TRIGGER guard_a1_escalation_approval BEFORE UPDATE ON ai_a1_escalation_approvals
 FOR EACH ROW EXECUTE FUNCTION safesphere_ai_approval_immutable();
CREATE TABLE analysis_run_text_escalation (
 job_id uuid PRIMARY KEY REFERENCES analysis_runs(job_id),
 approval_id uuid NOT NULL REFERENCES ai_a1_escalation_approvals(id),
 created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE ai_text_escalation_receipts (
 result_id uuid PRIMARY KEY REFERENCES ai_stage_results(id),
 task_id uuid NOT NULL,
 approval_id uuid NOT NULL REFERENCES ai_a1_escalation_approvals(id),
 primary_event_id uuid NOT NULL,
 stronger_event_id uuid NOT NULL UNIQUE,
 FOREIGN KEY(primary_event_id,task_id) REFERENCES ai_cost_events(id,task_id),
 FOREIGN KEY(stronger_event_id,task_id) REFERENCES ai_cost_events(id,task_id),
 CHECK(primary_event_id<>stronger_event_id)
);
