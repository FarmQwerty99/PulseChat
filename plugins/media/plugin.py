from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from core.context import KernelContext
from plugins.media.router import router

__all__ = ["router", "setup", "title"]

title = "Медиа"


async def setup(app: FastAPI, kernel: KernelContext) -> None:
    del kernel
    app.mount(
        "/plugins/media/static",
        StaticFiles(directory=Path(__file__).resolve().parent / "static"),
        name="media-static",
    )
