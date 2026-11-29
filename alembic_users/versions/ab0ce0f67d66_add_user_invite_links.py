"""Add shareable user invitation links.

Revision ID: ab0ce0f67d66
Revises: b6f1d3a9c2e4
"""

import sqlalchemy as sa
from alembic import op

revision = "ab0ce0f67d66"
down_revision = "b6f1d3a9c2e4"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "user_invite_links",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("role", sa.Integer(), nullable=False),
        sa.Column("tree", sa.String(), nullable=True),
        sa.Column("max_uses", sa.Integer(), nullable=False),
        sa.Column("uses", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("created_by", sa.String(36), nullable=True),
    )
    op.create_index("ix_user_invite_links_tree", "user_invite_links", ["tree"])


def downgrade():
    op.drop_table("user_invite_links")
