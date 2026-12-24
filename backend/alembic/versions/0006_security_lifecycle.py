"""SS-010 additive security and lifecycle schema."""
from pathlib import Path
from alembic import op
revision = "0006_security_lifecycle"
down_revision = "0005_comment_filter_index"
branch_labels = None
depends_on = None

def upgrade():
    sql = Path(__file__).with_suffix(".sql").read_text(encoding="utf-8")
    for statement in "\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("--")).split(";"):
        if statement.strip():
            op.execute(statement.strip())

def downgrade():
    raise RuntimeError("Security history must not be silently removed; reviewed forward fix or restore required.")
