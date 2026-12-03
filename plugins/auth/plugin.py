from __future__ import annotations

from fastapi import FastAPI
from sqlalchemy import delete

from core.context import KernelContext
from models import EmailVerification, RevokedToken
from models.base import utc_now
from plugins.auth.router import router

__all__ = ["router", "setup", "title"]

title = "Авторизация и профиль"


async def _cleanup_expired_records(kernel: KernelContext) -> None:
    async with kernel.db_session_factory() as session:
        await session.execute(
            delete(EmailVerification).where(EmailVerification.expires_at <= utc_now())
        )
        await session.execute(
            delete(RevokedToken).where(RevokedToken.expires_at <= utc_now())
        )
        await session.commit()


async def setup(app: FastAPI, kernel: KernelContext) -> None:
    del app
    for permission, description in (
        ("auth.profile.read", "Просмотр профиля пользователя"),
        ("auth.profile.update", "Изменение профиля пользователя"),
        ("auth.avatar.update", "Изменение аватара пользователя"),
        ("auth.security.manage", "Управление безопасностью аккаунта"),
    ):
        kernel.permissions.register_permission(
            permission,
            description,
            plugin_name="auth",
            default_roles=["user", "moderator", "superadmin"],
        )
    kernel.scheduler.add_interval_task(
        name="auth.cleanup_expired_records",
        func=lambda: _cleanup_expired_records(kernel),
        seconds=3600,
        plugin_name="auth",
    )

