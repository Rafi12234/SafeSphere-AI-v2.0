"""SS-032 multi-turn report revision threads."""
from pathlib import Path
from alembic import op
revision="0032_report_revisions"
down_revision="0031_telegram"
branch_labels=None
depends_on=None
def upgrade():
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))
def downgrade():
    raise RuntimeError("Preserve report revision provenance; forward fixes only.")
