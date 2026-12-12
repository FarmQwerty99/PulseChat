"""Add soft-leave fields to chat_members.

Revision ID: e2f9b1a48c31
Revises: c51e7a9d2f40
Create Date: 2026-12-12 20:42:00
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e2f9b1a48c31"
down_revision: Union[str, None] = "c51e7a9d2f40"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    member_columns = {column["name"] for column in inspector.get_columns("chat_members")}
    if "is_active" not in member_columns:
        op.add_column(
            "chat_members",
            sa.Column(
                "is_active",
                sa.Boolean(),
                nullable=False,
                server_default=sa.true(),
            ),
        )
    if "left_at" not in member_columns:
        op.add_column(
            "chat_members",
            sa.Column("left_at", sa.DateTime(timezone=True), nullable=True),
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    member_columns = {column["name"] for column in inspector.get_columns("chat_members")}
    if "left_at" in member_columns:
        op.drop_column("chat_members", "left_at")
    if "is_active" in member_columns:
        op.drop_column("chat_members", "is_active")
