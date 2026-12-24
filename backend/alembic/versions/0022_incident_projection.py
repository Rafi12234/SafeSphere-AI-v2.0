"""SS-020 real scoped incident projection and human review."""
from pathlib import Path
from alembic import op
revision="0022_incident_projection"
down_revision="0021_a2_approval_gate"
branch_labels=None
depends_on=None

def upgrade():
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))

def downgrade():
    raise RuntimeError("Use reviewed forward fix; preserve reviewer history.")
