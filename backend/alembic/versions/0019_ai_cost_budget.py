"""SS-013 immutable pricing snapshots and atomic spend reservations."""
from pathlib import Path
from alembic import op
revision = "0019_ai_cost_budget"
down_revision = "0018_ai_result_contract"
branch_labels = None
depends_on = None

def upgrade():
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))

def downgrade():
    raise RuntimeError("Use a reviewed forward fix; preserve financial records.")
