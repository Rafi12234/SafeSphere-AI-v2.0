"""SS-042 signed webhook inbox."""
from pathlib import Path
from alembic import op
revision = "0011_webhook_inbox"
down_revision = "0010_batch_foundation"
branch_labels = None
depends_on = None

def upgrade():
    sql = Path(__file__).with_suffix(".sql").read_text(encoding="utf-8")
    for statement in "\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("--")).split(";"):
        if statement.strip():
            op.execute(statement.strip())

def downgrade():
    raise RuntimeError("Preserve verified event history; use reviewed forward fix.")
