"""SS-022 real evidence snapshots."""
from pathlib import Path
from alembic import op
revision="0026_evidence_snapshots"
down_revision="0025_a1_escalation"
branch_labels=None
depends_on=None

def upgrade():
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))

def downgrade():
    raise RuntimeError("Preserve evidence custody; reviewed forward fix only.")
