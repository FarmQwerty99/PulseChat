"""Add reverse and friendship lookup indexes.

Revision ID: c51e7a9d2f40
Revises: d8a4c73e19b2
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c51e7a9d2f40"
down_revision: Union[str, None] = "d8a4c73e19b2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ix_messages_chat_created already covers (chat_id, created_at).
    inspector = sa.inspect(op.get_bind())
    indexes = {
        table: {index["name"] for index in inspector.get_indexes(table)}
        for table in ("chat_members", "friendships")
    }

    if "ix_chat_members_user_chat" not in indexes["chat_members"]:
        op.create_index(
            "ix_chat_members_user_chat",
            "chat_members",
            ["user_id", "chat_id"],
        )
    if "ix_friendships_requester_addressee_status" not in indexes["friendships"]:
        op.create_index(
            "ix_friendships_requester_addressee_status",
            "friendships",
            ["requester_id", "addressee_id", "status"],
        )
    if "ix_friendships_addressee_requester_status" not in indexes["friendships"]:
        op.create_index(
            "ix_friendships_addressee_requester_status",
            "friendships",
            ["addressee_id", "requester_id", "status"],
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    indexes = {
        table: {index["name"] for index in inspector.get_indexes(table)}
        for table in ("chat_members", "friendships")
    }
    if "ix_friendships_addressee_requester_status" in indexes["friendships"]:
        op.drop_index(
            "ix_friendships_addressee_requester_status",
            table_name="friendships",
        )
    if "ix_friendships_requester_addressee_status" in indexes["friendships"]:
        op.drop_index(
            "ix_friendships_requester_addressee_status",
            table_name="friendships",
        )
    if "ix_chat_members_user_chat" in indexes["chat_members"]:
        op.drop_index("ix_chat_members_user_chat", table_name="chat_members")
