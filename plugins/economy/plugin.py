from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from plugins.economy.router import router
from plugins.economy.service import ensure_economy_seeded

title = "Экономика и Пульсы"


async def setup(app: FastAPI, kernel) -> None:
    app.state.cache = kernel.cache
    static_dir = Path(__file__).parent / "static"
    if static_dir.exists() and not any(
        getattr(r, "path", None) == "/plugins/economy/static" for r in app.routes
    ):
        app.mount(
            "/plugins/economy/static",
            StaticFiles(directory=str(static_dir)),
            name="economy_static",
        )
    async with kernel.db_session_factory() as session:
        await ensure_economy_seeded(session)