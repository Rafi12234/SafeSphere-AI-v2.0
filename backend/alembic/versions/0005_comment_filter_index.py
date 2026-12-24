"""SS-009: indexed content type timeline filters."""
from pathlib import Path
from alembic import op

revision = "0005_comment_filter_index"
down_revision = "0004_comment_versions"
branch_labels = None
depends_on = None


def upgrade():
    sql = Path(__file__).with_suffix(".sql").read_text(encoding="utf-8")
    op.execute("\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("--")).strip())


def downgrade():
    op.drop_index("ix_comments_post_type_timeline", table_name="social_comments")
