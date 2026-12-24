"""SS-044 generation-specific keys and durable retirement metadata."""
from pathlib import Path
from alembic import op

revision = "0017_media_retirement"
down_revision = "0016_fault_hardening"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade():
    raise RuntimeError("Use a reviewed forward fix; never reuse retired storage keys.")
