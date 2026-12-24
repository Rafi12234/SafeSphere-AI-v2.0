"""SS-033 manual export packages, step-up approvals and receipts."""
from pathlib import Path
from alembic import op
revision="0033_delivery_packages"
down_revision="0032_report_revisions"
branch_labels=None
depends_on=None
def upgrade():
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))
def downgrade():
    raise RuntimeError("Preserve consent and receipt provenance; forward fixes only.")
