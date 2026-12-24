"""SS-007 bounded reconciliation."""
from pathlib import Path
from alembic import op
revision = "0009_reconciliation"
down_revision = "0008_meta_rate_buckets"
branch_labels = None
depends_on = None

def upgrade():
    sql = Path(__file__).with_suffix(".sql").read_text(encoding="utf-8")
    for statement in "\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("--")).split(";"):
        if statement.strip():
            op.execute(statement.strip())

def downgrade():
    raise RuntimeError("Preserve synchronization history; use reviewed forward fix.")
