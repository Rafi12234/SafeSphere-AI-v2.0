"""SS-008: versioned content, scoped outbox and sync state.

Revision ID: 0004_comment_versions
Revises: 0003_comment_attachments
"""
from pathlib import Path
from alembic import op

revision = "0004_comment_versions"
down_revision = "0003_comment_attachments"
branch_labels = None
depends_on = None


def upgrade():
    # Adjacent SQL is the reviewed source for manual Neon migrations and CI.
    sql = Path(__file__).with_suffix(".sql").read_text(encoding="utf-8")
    sql = "\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("--"))
    for statement in sql.split(";"):
        if statement.strip():
            op.execute(statement.strip())


def downgrade():
    raise RuntimeError("Version history/outbox may contain evidence. Use a reviewed forward fix or approved restore.")
