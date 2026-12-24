"""Durable Page comment ingestion queue and indexed real comment reads.

Revision ID: 0002_comment_ingestion
Revises: 0001_baseline

Safe to run against an existing Neon database that has been stamped at
0001_baseline. No table is dropped or rewritten; old simulated data is kept.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0002_comment_ingestion"
down_revision: Union[str, None] = "0001_baseline"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("social_comments", sa.Column("author_display_name", sa.Text(), nullable=True))
    op.create_index(
        "ix_social_comments_real_post_keyset",
        "social_comments", ["workspace_id", "post_id", "id"],
        unique=False, postgresql_where=sa.text("is_demo = false"),
    )

    op.create_table(
        "comment_ingestion_jobs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("connection_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("post_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("status", sa.Text(), nullable=False, server_default="pending"),
        sa.Column("next_cursor", sa.Text(), nullable=True),
        sa.Column("pages_fetched", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("comments_fetched", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("attempts", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_owner", sa.Text(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending','running','retry','completed','failed','cancelled')",
            name="ck_comment_ingestion_status",
        ),
        sa.CheckConstraint("pages_fetched >= 0 AND comments_fetched >= 0 AND attempts >= 0 AND retry_count >= 0",
                           name="ck_comment_ingestion_counters"),
        sa.ForeignKeyConstraint(
            ["post_id", "workspace_id", "connection_id"],
            ["social_posts.id", "social_posts.workspace_id", "social_posts.connection_id"],
            ondelete="CASCADE",
            name="fk_comment_ingestion_post_scope",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.id"], ondelete="SET NULL",
            name="fk_comment_ingestion_creator",
        ),
    )
    op.create_index(
        "ix_comment_ingestion_claim",
        "comment_ingestion_jobs", ["status", "available_at", "lease_until", "created_at"],
    )
    op.create_index(
        "ix_comment_ingestion_workspace",
        "comment_ingestion_jobs", ["workspace_id", "created_at"],
    )
    op.create_index(
        "uq_comment_ingestion_active_post",
        "comment_ingestion_jobs", ["workspace_id", "post_id"], unique=True,
        postgresql_where=sa.text("status IN ('pending','running','retry')"),
    )


def downgrade() -> None:
    op.drop_index("uq_comment_ingestion_active_post", table_name="comment_ingestion_jobs")
    op.drop_index("ix_comment_ingestion_workspace", table_name="comment_ingestion_jobs")
    op.drop_index("ix_comment_ingestion_claim", table_name="comment_ingestion_jobs")
    op.drop_table("comment_ingestion_jobs")
    op.drop_index("ix_social_comments_real_post_keyset", table_name="social_comments")
    op.drop_column("social_comments", "author_display_name")
