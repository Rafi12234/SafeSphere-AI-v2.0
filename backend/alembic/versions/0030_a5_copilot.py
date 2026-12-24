"""SS-029 A5 durable turns and independent metering."""
from pathlib import Path
from alembic import op
revision="0030_a5_copilot"
down_revision="0029_a4_report_jobs"
branch_labels=None
depends_on=None
def upgrade():
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))
def downgrade():
    raise RuntimeError("Preserve actual usage and review provenance; forward fixes only.")
