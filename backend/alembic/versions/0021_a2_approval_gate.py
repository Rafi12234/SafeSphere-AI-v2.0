"""SS-019 separate media model and transfer approval."""
from pathlib import Path
from alembic import op
revision = "0021_a2_approval_gate"
down_revision = "0020_a1_approval_gate"
branch_labels = None
depends_on = None

def upgrade():
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))

def downgrade():
    raise RuntimeError("Use a reviewed forward fix; preserve approval history.")
