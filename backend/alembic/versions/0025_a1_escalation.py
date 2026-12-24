"""SS-016 approved stronger-model escalation receipts."""
from pathlib import Path
from alembic import op
revision="0025_a1_escalation"
down_revision="0024_a1_async_batch"
branch_labels=None
depends_on=None

def upgrade():
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))

def downgrade():
    raise RuntimeError("Preserve actual inference receipts; reviewed forward fix only.")
