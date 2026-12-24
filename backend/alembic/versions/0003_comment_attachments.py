"""Store normalized Facebook attachment metadata; no binary files are stored.

Revision ID: 0003_comment_attachments
Revises: 0002_comment_ingestion
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0003_comment_attachments"
down_revision = "0002_comment_ingestion"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("social_comments", sa.Column(
        "attachment_metadata", postgresql.JSONB(none_as_null=True), nullable=True,
    ))


def downgrade() -> None:
    op.drop_column("social_comments", "attachment_metadata")
