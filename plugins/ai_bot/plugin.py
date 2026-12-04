from __future__ import annotations

import asyncio
from typing import Any

from fastapi import FastAPI

from core.context import KernelContext
from core.logger import get_logger
from plugins.ai_bot.router import clear_ai_history, router
from plugins.ai_bot.service import ensure_personal_chat, generate_reply

__all__ = ["router", "setup", "title"]

title = "Персональный ИИ"
_background_tasks: set[asyncio.Task[None]] = set()
logger = get_logger(__name__)


async def setup(app: FastAPI, kernel: KernelContext) -> None:
    app.add_api_route(
        "/api/ai/clear-history",
        clear_ai_history,
        methods=["POST"],
        name="clear_ai_history",
    )

    async def ensure_for_registered_user(payload: dict[str, Any]) -> None:
        user_id = payload.get("user_id")
        if isinstance(user_id, int) and not isinstance(user_id, bool):
            await ensure_personal_chat(kernel, user_id)

    def schedule_reply(payload: dict[str, Any]) -> None:
        task = asyncio.create_task(generate_reply(kernel, payload))
        _background_tasks.add(task)

        def finish(completed: asyncio.Task[None]) -> None:
            _background_tasks.discard(completed)
            if completed.cancelled():
                return
            error = completed.exception()
            if error is not None:
                logger.error(
                    "Background Gemini task failed",
                    exc_info=(type(error), error, error.__traceback__),
                    extra={"module_context": "ai_bot"},
                )
                asyncio.create_task(
                    kernel.registry.record_error(
                        "ai_bot",
                        "Не удалось обработать сообщение персонального ИИ.",
                    )
                )
            else:
                asyncio.create_task(kernel.registry.record_success("ai_bot"))

        task.add_done_callback(finish)

    async def ensure_for_chat_list(payload: dict[str, Any]) -> None:
        user_id = payload.get("user_id")
        if isinstance(user_id, int) and not isinstance(user_id, bool):
            await ensure_personal_chat(kernel, user_id)

    await kernel.event_bus.subscribe(
        "user.registered",
        ensure_for_registered_user,
        plugin_name="ai_bot",
    )
    await kernel.event_bus.subscribe(
        "ai.ensure_chat",
        ensure_for_chat_list,
        plugin_name="ai_bot",
    )
    await kernel.event_bus.subscribe(
        "message.created",
        schedule_reply,
        plugin_name="ai_bot",
    )
