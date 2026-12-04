from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from core.context import KernelContext
from core.hooks import HookResult
from plugins.social.router import router
from plugins.social.service import before_message_send

__all__ = ["router", "setup", "title"]

title = "Друзья и контакты"
PLUGIN_NAME = "social"


async def setup(app: FastAPI, kernel: KernelContext) -> None:
    static_dir = Path(__file__).resolve().parent / "static"
    app.mount(
        "/plugins/social/static",
        StaticFiles(directory=static_dir),
        name="social-static",
    )

    async def notify_friend_request(payload: dict[str, Any]) -> None:
        await kernel.ws_manager.send_personal(
            int(payload["target_user_id"]),
            {
                "type": "social.friend_request",
                "request_id": int(payload["request_id"]),
                "from_user": payload["from_user"],
            },
        )

    async def notify_friend_accepted(payload: dict[str, Any]) -> None:
        await kernel.ws_manager.send_personal(
            int(payload["recipient_id"]),
            {
                "type": "social.friend_accepted",
                "user": payload["user"],
            },
        )

    async def privacy_hook(context: dict[str, Any]) -> HookResult | dict[str, Any]:
        return await before_message_send(context, kernel)

    await kernel.event_bus.subscribe(
        "social.friend_request_sent",
        notify_friend_request,
        plugin_name=PLUGIN_NAME,
    )
    await kernel.event_bus.subscribe(
        "social.friendship_accepted",
        notify_friend_accepted,
        plugin_name=PLUGIN_NAME,
    )
    kernel.hooks.register(
        "before_message_send",
        privacy_hook,
        plugin_name=PLUGIN_NAME,
        priority=10,
    )
