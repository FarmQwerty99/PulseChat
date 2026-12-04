from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from core.context import KernelContext
from plugins.chat.router import router

__all__ = ["router", "setup", "title"]

title = "Чаты"


async def setup(app: FastAPI, kernel: KernelContext) -> None:
    del kernel
    app.mount(
        "/plugins/chat/static",
        StaticFiles(directory=Path(__file__).resolve().parent / "static"),
        name="chat-static",
    )
