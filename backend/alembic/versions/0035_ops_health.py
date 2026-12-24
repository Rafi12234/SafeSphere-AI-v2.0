"""SS-037 operational health samples."""
from pathlib import Path
from alembic import op
revision="0035_ops_health"
down_revision="0034_billing_review"
branch_labels=None
depends_on=None
def upgrade():
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))
def downgrade():
    op.execute("DROP TABLE ops_health_samples; DROP TABLE ops_worker_heartbeats")
