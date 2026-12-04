from __future__ import annotations

import secrets
from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, Integer, String, false
from sqlalchemy.orm import Mapped, mapped_column, validates

from models.base import Base, utc_now


def _new_public_id() -> str:
    return str(secrets.randbelow(900_000) + 100_000)


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("username = lower(username)", name="username_lowercase"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    public_id: Mapped[str] = mapped_column(
        String(12),
        unique=True,
        index=True,
        default=_new_public_id,
    )
    username: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    username_changed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    display_name: Mapped[str] = mapped_column(String(80))
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    avatar_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    bio: Mapped[str | None] = mapped_column(String(500), nullable=True)
    global_role: Mapped[str] = mapped_column(String(24), default="user", server_default="user")
    is_banned: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default=false(),
    )
    ban_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    banned_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        index=True,
    )

    @validates("username")
    def normalize_username(self, _key: str, value: str) -> str:
        del _key
        return value.strip().lower()


class EmailVerification(Base):
    __tablename__ = "email_verifications"
    __table_args__ = (
        CheckConstraint("length(code) = 6", name="code_six_digits"),
        CheckConstraint(
            "purpose IN ('register', 'reset_password')",
            name="valid_purpose",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(320), index=True)
    code: Mapped[str] = mapped_column(String(6))
    purpose: Mapped[str] = mapped_column(String(24))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    is_used: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default=false(),
    )

    @validates("code")
    def validate_code(self, _key: str, value: str) -> str:
        del _key
        if len(value) != 6 or not value.isascii() or not value.isdigit():
            raise ValueError("Verification codes must contain exactly six digits")
        return value


class RevokedToken(Base):
    __tablename__ = "revoked_tokens"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    jti: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
