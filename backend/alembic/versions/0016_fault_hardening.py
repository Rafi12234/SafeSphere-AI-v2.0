"""SS-011 same-type edit invalidation for progress polling."""
from pathlib import Path
from alembic import op
revision="0016_fault_hardening"
down_revision="0015_progress_statistics"
branch_labels=None
depends_on=None
def upgrade():
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))
def downgrade():
    raise RuntimeError("Use reviewed forward fix.")
