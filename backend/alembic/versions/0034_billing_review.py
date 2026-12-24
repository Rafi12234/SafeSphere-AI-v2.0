"""SS-035 commercial ledger review and receipt identity."""
from pathlib import Path
from alembic import op
revision="0034_billing_review"
down_revision="0033_delivery_packages"
branch_labels=None
depends_on=None
def upgrade():
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))
def downgrade():
    raise RuntimeError("Preserve financial evidence; reviewed forward fixes only.")
