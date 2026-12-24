"""SS-050 durable run and independent fresh batch foundation."""
from pathlib import Path
from alembic import op
revision = "0014_analysis_runs"
down_revision = "0013_processing_queue"
branch_labels = None
depends_on = None

def upgrade():
    sql = Path(__file__).with_suffix(".sql").read_text(encoding="utf-8")
    for statement in "\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("--")).split(";"):
        if statement.strip():
            op.execute(statement.strip())

def downgrade():
    raise RuntimeError("Preserve run history; use reviewed forward fix.")
