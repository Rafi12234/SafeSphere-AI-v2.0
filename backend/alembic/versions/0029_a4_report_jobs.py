"""SS-026 durable report versions and A4 metering."""
from pathlib import Path
from alembic import op
revision="0029_a4_report_jobs"
down_revision="0028_policy_chunks"
branch_labels=None
depends_on=None
def upgrade():
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))
def downgrade():
    raise RuntimeError("Retain report provenance and actual charges; forward fixes only.")
