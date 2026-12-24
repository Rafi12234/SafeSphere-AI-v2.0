-- Explicitly reviewed paid Gemini transfer approvals; no approvals seeded.
ALTER TABLE ai_text_transfer_approvals DROP CONSTRAINT ai_text_transfer_approvals_provider_check;
ALTER TABLE ai_text_transfer_approvals ADD CONSTRAINT ai_text_transfer_approvals_provider_check CHECK(provider IN ('openai','ollama_local','gemini_paid'));
ALTER TABLE ai_media_transfer_approvals DROP CONSTRAINT ai_media_transfer_approvals_provider_check;
ALTER TABLE ai_media_transfer_approvals ADD CONSTRAINT ai_media_transfer_approvals_provider_check CHECK(provider IN ('openai','ollama_local','gemini_paid'));
