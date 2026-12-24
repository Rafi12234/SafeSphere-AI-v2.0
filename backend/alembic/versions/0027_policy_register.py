"""SS-023 public official policy source register."""
from pathlib import Path
from alembic import op
revision="0027_policy_register"
down_revision="0026_evidence_snapshots"
branch_labels=None
depends_on=None
def upgrade():
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))
def downgrade():
    raise RuntimeError("Retain legal source provenance; forward fixes only.")
