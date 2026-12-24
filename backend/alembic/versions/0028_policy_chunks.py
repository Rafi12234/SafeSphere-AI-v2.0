"""SS-024 versioned policy chunks and optional vector index."""
from pathlib import Path
from alembic import op
revision="0028_policy_chunks"
down_revision="0027_policy_register"
branch_labels=None
depends_on=None
def upgrade():
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))
def downgrade():
    raise RuntimeError("Preserve policy citation provenance; forward fixes only.")
