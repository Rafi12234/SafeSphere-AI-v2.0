"""SS-016 approved online microbatch actual shared usage."""
from pathlib import Path
from alembic import op
revision="0023_a1_microbatch"
down_revision="0022_incident_projection"
branch_labels=None
depends_on=None

def upgrade():
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))

def downgrade():
    raise RuntimeError("Preserve shared provider charge receipts; forward fixes only.")
