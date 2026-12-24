"""SS-016 durable asynchronous Batch API."""
from pathlib import Path
from alembic import op
revision="0024_a1_async_batch"
down_revision="0023_a1_microbatch"
branch_labels=None
depends_on=None

def upgrade():
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))

def downgrade():
    raise RuntimeError("Retain provider receipts; reviewed forward fix only.")
