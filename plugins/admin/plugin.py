from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from core.context import KernelContext
from core.logger import get_logger
from plugins.admin.router import reports_router, router
from plugins.admin.service import ensure_initial_admin, maintain_admin_state

__all__ = ["router", "setup", "title"]

logger = get_logger(__name__)
PLUGIN_NAME = "admin"
title = "Модерация и администрирование"


async def setup(app: FastAPI, kernel: KernelContext) -> None:
    static_dir = Path(__file__).resolve().parent / "static"
    app.mount(
        "/plugins/admin/static",
        StaticFiles(directory=static_dir),
        name="admin-static",
    )
    app.include_router(reports_router, prefix="/api")

    for permission, description, roles in (
        (
            "reports.create",
            "Создание жалоб на сообщения и пользователей",
            ["user", "moderator", "admin", "superadmin"],
        ),
        (
            "reports.review",
            "Просмотр и обработка жалоб",
            ["moderator", "admin"],
        ),
        (
            "users.ban",
            "Блокировка и разблокировка учетных записей",
            ["moderator", "admin"],
        ),
        (
            "users.role",
            "Изменение ролей пользователей",
            ["admin"],
        ),
        (
            "audit.read",
            "Просмотр журнала аудита",
            ["moderator", "admin"],
        ),
    ):
        kernel.permissions.register_permission(
            permission,
            description,
            plugin_name=PLUGIN_NAME,
            default_roles=roles,
        )

    async def on_user_registered(payload: dict[str, object]) -> None:
        del payload
        await ensure_initial_admin(kernel)

    await kernel.event_bus.subscribe(
        "user.registered",
        on_user_registered,
        plugin_name=PLUGIN_NAME,
    )
    try:
        await ensure_initial_admin(kernel)
    except Exception:
        logger.exception(
            "Initial administrator setup failed; maintenance will retry",
            extra={"module_context": PLUGIN_NAME},
        )
    kernel.scheduler.add_interval_task(
        name="admin.maintenance",
        func=lambda: maintain_admin_state(kernel),
        seconds=5,
        plugin_name=PLUGIN_NAME,
    )
