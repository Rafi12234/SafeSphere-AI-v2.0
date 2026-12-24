-- Allow explicitly reviewed local processing; preserve provider allowlist.
ALTER TABLE ai_text_transfer_approvals DROP CONSTRAINT ai_text_transfer_approvals_provider_check;
ALTER TABLE ai_text_transfer_approvals ADD CONSTRAINT ai_text_transfer_approvals_provider_check CHECK(provider IN ('openai','ollama_local'));
ALTER TABLE ai_media_transfer_approvals DROP CONSTRAINT ai_media_transfer_approvals_provider_check;
ALTER TABLE ai_media_transfer_approvals ADD CONSTRAINT ai_media_transfer_approvals_provider_check CHECK(provider IN ('openai','ollama_local'));
