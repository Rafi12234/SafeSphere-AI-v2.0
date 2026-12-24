-- SS-035: append-only commercial review, no payment processing.
CREATE INDEX ix_billing_reservations_workspace ON ai_cost_reservations(workspace_id,id);
CREATE INDEX ix_billing_a4_workspace ON a4_report_jobs(workspace_id,id);
CREATE INDEX ix_billing_a5_workspace ON a5_turns(workspace_id,id);
CREATE VIEW billing_actual_events AS
 SELECT e.id,r.workspace_id,r.job_id AS execution_id,
 CASE WHEN r.stage='text' THEN 'A1' WHEN r.stage IN ('image','gif','video','fusion') THEN 'A2' ELSE 'unclassified' END AS agent,
 r.stage,e.provider,e.provider_request_id,r.price_id,e.units,e.direct_usd,e.markup_usd,e.total_usd,e.created_at
 FROM ai_cost_events e JOIN ai_cost_reservations r ON r.id=e.reservation_id
 UNION ALL
 SELECT e.id,j.workspace_id,j.id,'A4','report',m.provider,e.provider_request_id,e.price_id,e.units,e.direct_usd,e.markup_usd,e.total_usd,e.created_at
 FROM ai_report_cost_events e JOIN a4_report_jobs j ON j.id=e.job_id JOIN ai_price_catalog p ON p.id=e.price_id JOIN model_registry m ON m.id=p.model_revision_id
 UNION ALL
 SELECT e.id,t.workspace_id,t.id,'A5','copilot',m.provider,e.provider_request_id,e.price_id,e.units,e.direct_usd,e.markup_usd,e.total_usd,e.created_at
 FROM ai_copilot_cost_events e JOIN a5_turns t ON t.id=e.turn_id JOIN ai_price_catalog p ON p.id=e.price_id JOIN model_registry m ON m.id=p.model_revision_id;
CREATE VIEW billing_held_reservations AS
 SELECT workspace_id,job_id AS execution_id,CASE WHEN stage='text' THEN 'A1' ELSE 'A2' END AS agent,status,reserved_usd
 FROM ai_cost_reservations WHERE status IN ('reserved','submitted','ambiguous')
 UNION ALL SELECT workspace_id,id,'A4',status,reserved_usd FROM a4_report_jobs WHERE reserved_usd>0
 UNION ALL SELECT workspace_id,id,'A5',status,reserved_usd FROM a5_turns WHERE reserved_usd>0;
CREATE TABLE billing_cap_changes (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),workspace_id uuid NOT NULL REFERENCES workspaces(id),actor_user_id uuid NOT NULL REFERENCES users(id),
 request_id uuid NOT NULL,previous_cap numeric,new_cap numeric NOT NULL CHECK(new_cap>=0 AND new_cap<1000000000),
 reason text NOT NULL CHECK(length(reason) BETWEEN 1 AND 500),created_at timestamptz NOT NULL DEFAULT now(),UNIQUE(workspace_id,request_id)
);
CREATE TABLE billing_statement_reviews (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),workspace_id uuid NOT NULL REFERENCES workspaces(id),actor_user_id uuid NOT NULL REFERENCES users(id),
 request_id uuid NOT NULL,period_start date NOT NULL,period_end date NOT NULL,provider text NOT NULL CHECK(length(provider) BETWEEN 1 AND 64),
 statement_direct_usd numeric NOT NULL CHECK(statement_direct_usd>=0),recorded_direct_usd numeric NOT NULL CHECK(recorded_direct_usd>=0),
 statement_sha256 text NOT NULL CHECK(statement_sha256 ~ '^[0-9a-f]{64}$'),note text NOT NULL CHECK(length(note) BETWEEN 1 AND 500),
 created_at timestamptz NOT NULL DEFAULT now(),UNIQUE(workspace_id,request_id),CHECK(period_end>period_start AND period_end-period_start<=366)
);
CREATE TABLE billing_adjustments (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),workspace_id uuid NOT NULL REFERENCES workspaces(id),actor_user_id uuid NOT NULL REFERENCES users(id),
 request_id uuid NOT NULL,statement_review_id uuid NOT NULL REFERENCES billing_statement_reviews(id),amount_usd numeric NOT NULL CHECK(amount_usd<>0),
 reason text NOT NULL CHECK(length(reason) BETWEEN 1 AND 500),created_at timestamptz NOT NULL DEFAULT now(),UNIQUE(workspace_id,request_id)
);
CREATE TRIGGER guard_billing_cap BEFORE UPDATE OR DELETE ON billing_cap_changes FOR EACH ROW EXECUTE FUNCTION safesphere_cost_immutable();
CREATE TRIGGER guard_billing_statement BEFORE UPDATE OR DELETE ON billing_statement_reviews FOR EACH ROW EXECUTE FUNCTION safesphere_cost_immutable();
CREATE TRIGGER guard_billing_adjustment BEFORE UPDATE OR DELETE ON billing_adjustments FOR EACH ROW EXECUTE FUNCTION safesphere_cost_immutable();
-- Cross-agent receipt uniqueness. Existing collisions are not silently erased.
CREATE TABLE billing_provider_receipts (
 provider text NOT NULL,request_id text NOT NULL,source text NOT NULL,source_id uuid NOT NULL,
 PRIMARY KEY(provider,request_id),UNIQUE(source,source_id)
);
INSERT INTO billing_provider_receipts(provider,request_id,source,source_id)
 SELECT provider,provider_request_id,'stage',id FROM ai_cost_events
 UNION ALL SELECT 'openai',provider_request_id,'report',id FROM ai_report_cost_events
 UNION ALL SELECT 'openai',provider_request_id,'copilot',id FROM ai_copilot_cost_events;
CREATE FUNCTION ss_register_billing_receipt() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_TABLE_NAME='ai_cost_events' THEN
 INSERT INTO billing_provider_receipts VALUES(NEW.provider,NEW.provider_request_id,'stage',NEW.id);
 ELSIF TG_TABLE_NAME='ai_report_cost_events' THEN
 INSERT INTO billing_provider_receipts VALUES('openai',NEW.provider_request_id,'report',NEW.id);
 ELSE
 INSERT INTO billing_provider_receipts VALUES('openai',NEW.provider_request_id,'copilot',NEW.id);
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER billing_receipt_stage AFTER INSERT ON ai_cost_events FOR EACH ROW EXECUTE FUNCTION ss_register_billing_receipt();
CREATE TRIGGER billing_receipt_report AFTER INSERT ON ai_report_cost_events FOR EACH ROW EXECUTE FUNCTION ss_register_billing_receipt();
CREATE TRIGGER billing_receipt_copilot AFTER INSERT ON ai_copilot_cost_events FOR EACH ROW EXECUTE FUNCTION ss_register_billing_receipt();
