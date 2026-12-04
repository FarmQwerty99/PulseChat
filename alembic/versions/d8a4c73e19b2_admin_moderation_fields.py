"""Add persistent moderation details and timed bans.

Revision ID: d8a4c73e19b2
Revises: b1c1e012939c
Create Date: 2026-12-04 20:56:00
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d8a4c73e19b2"
down_revision: Union[str, None] = "b1c1e012939c"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    user_columns = {column["name"] for column in inspector.get_columns("users")}
    report_columns = {
        column["name"] for column in inspector.get_columns("moderation_reports")
    }
    if "banned_until" not in user_columns:
        op.add_column(
            "users",
            sa.Column("banned_until", sa.DateTime(timezone=True), nullable=True),
        )
    if "details" not in report_columns:
        op.add_column(
            "moderation_reports",
            sa.Column("details", sa.Text(), nullable=True),
        )
    if "message_snapshot" not in report_columns:
        op.add_column(
            "moderation_reports",
            sa.Column("message_snapshot", sa.Text(), nullable=True),
        )
    report_info = {
        column["name"]: column for column in inspector.get_columns("moderation_reports")
    }
    chat_id_nullable = report_info["chat_id"]["nullable"]
    status_default = report_info["status"]["default"]
    if not chat_id_nullable or status_default not in {"'pending'", "pending"}:
        with op.batch_alter_table("moderation_reports") as batch_op:
            if not chat_id_nullable:
                batch_op.alter_column(
                    "chat_id",
                    existing_type=sa.Integer(),
                    nullable=True,
                )
            if status_default not in {"'pending'", "pending"}:
                batch_op.alter_column(
                    "status",
                    existing_type=sa.String(length=16),
                    server_default="pending",
                )
    op.execute(
        sa.text("UPDATE moderation_reports SET status = 'pending' WHERE status = 'open'")
    )


def downgrade() -> None:
    op.execute(
        sa.text("UPDATE moderation_reports SET status = 'open' WHERE status = 'pending'")
    )
    with op.batch_alter_table("moderation_reports") as batch_op:
        batch_op.alter_column(
            "status",
            existing_type=sa.String(length=16),
            server_default="open",
        )
    op.drop_column("moderation_reports", "message_snapshot")
    op.drop_column("moderation_reports", "details")
    op.drop_column("users", "banned_until")
