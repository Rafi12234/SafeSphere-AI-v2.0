"""SS-043 author cache and human-supplied link provenance."""
from pathlib import Path
from alembic import op
revision = "0007_author_metadata"
down_revision = "0006_security_lifecycle"
branch_labels = None
depends_on = None

def upgrade():
    sql = Path(__file__).with_suffix(".sql").read_text(encoding="utf-8")
    op.execute("\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("--")).strip())

def downgrade():
    raise RuntimeError("Review data removal and use a forward fix or approved restore.")
