"""Local trial exact stored input consent."""
from pathlib import Path
from alembic import op
revision="0039_gemini_free_trial"
down_revision="0038_gemini_paid_provider"
branch_labels=None
depends_on=None
def upgrade():
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))
def downgrade():
    op.execute("DROP TABLE gemini_free_run_inputs; DROP TABLE gemini_free_run_consents")
