"""Durable per-project Gemini quota and in-flight state."""
from pathlib import Path
from alembic import op

revision = "0040_gemini_project_scheduler"
down_revision = "0039_gemini_free_trial"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade():
    op.execute("DROP TABLE gemini_project_quota")
