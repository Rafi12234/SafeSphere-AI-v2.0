"""Allow explicitly reviewed paid Gemini transfers."""
from pathlib import Path
from alembic import op
revision="0038_gemini_paid_provider"
down_revision="0037_local_provider"
branch_labels=None
depends_on=None
def upgrade():
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))
def downgrade():
    op.execute("""ALTER TABLE ai_text_transfer_approvals DROP CONSTRAINT ai_text_transfer_approvals_provider_check;
    ALTER TABLE ai_text_transfer_approvals ADD CONSTRAINT ai_text_transfer_approvals_provider_check CHECK(provider IN ('openai','ollama_local'));
    ALTER TABLE ai_media_transfer_approvals DROP CONSTRAINT ai_media_transfer_approvals_provider_check;
    ALTER TABLE ai_media_transfer_approvals ADD CONSTRAINT ai_media_transfer_approvals_provider_check CHECK(provider IN ('openai','ollama_local'));""")
