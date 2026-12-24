"""SS-012 versioned model and result contracts."""
from pathlib import Path
from alembic import op
revision = "0018_ai_result_contract"
down_revision = "0017_media_retirement"
branch_labels = None
depends_on = None

def upgrade():
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))

def downgrade():
    raise RuntimeError("Use a reviewed forward fix; preserve immutable results.")
