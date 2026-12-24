"""SS-006 shared Meta rate budget."""
from pathlib import Path
from alembic import op
revision = "0008_meta_rate_buckets"
down_revision = "0007_author_metadata"
branch_labels = None
depends_on = None

def upgrade():
    sql = Path(__file__).with_suffix(".sql").read_text(encoding="utf-8")
    op.execute("\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("--")).strip())

def downgrade():
    raise RuntimeError("Do not discard cooldown state automatically; use reviewed forward fix.")
