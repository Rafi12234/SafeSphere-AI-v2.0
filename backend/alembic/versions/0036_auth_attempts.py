"""SS-039 authentication rate limits."""
from pathlib import Path
from alembic import op
revision="0036_auth_attempts"
down_revision="0035_ops_health"
branch_labels=None
depends_on=None
def upgrade():
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))
def downgrade():
    op.execute("DROP TABLE auth_attempt_buckets")
