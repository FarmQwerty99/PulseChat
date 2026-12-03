from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Literal

PluginStatus = Literal["online", "degraded", "offline"]
_CIRCUIT_BREAKER_THRESHOLD = 5


@dataclass(slots=True)
class PluginInfo:
    name: str
    title: str
    status: PluginStatus = "online"
    error_message: str | None = None
    error_count: int = 0
    last_updated: str = ""

    def __post_init__(self) -> None:
        if not self.last_updated:
            self.last_updated = datetime.now(timezone.utc).isoformat()


class PluginRegistry:
    def __init__(self) -> None:
        self._plugins: dict[str, PluginInfo] = {}
        self._lock = asyncio.Lock()

    async def register(
        self,
        name: str,
        title: str | None = None,
        status: PluginStatus = "online",
        error_message: str | None = None,
    ) -> None:
        async with self._lock:
            current = self._plugins.get(name)
            self._plugins[name] = PluginInfo(
                name=name,
                title=title or (current.title if current else name),
                status=status,
                error_message=error_message,
                error_count=current.error_count if current else 0,
            )

    async def record_error(
        self,
        name: str,
        error_message: str,
        *,
        title: str | None = None,
        offline: bool = False,
    ) -> None:
        async with self._lock:
            info = self._plugins.get(name)
            if info is None:
                info = PluginInfo(name=name, title=title or name)
                self._plugins[name] = info
            info.error_count += 1
            info.error_message = error_message
            info.status = (
                "offline"
                if offline
                else "degraded"
                if info.error_count >= _CIRCUIT_BREAKER_THRESHOLD
                else "online"
            )
            info.last_updated = datetime.now(timezone.utc).isoformat()

    async def record_success(self, name: str) -> None:
        async with self._lock:
            info = self._plugins.get(name)
            if info is None:
                return
            info.error_count = 0
            info.error_message = None
            info.status = "online"
            info.last_updated = datetime.now(timezone.utc).isoformat()

    async def get(self, name: str) -> PluginInfo | None:
        async with self._lock:
            item = self._plugins.get(name)
            return PluginInfo(**asdict(item)) if item else None

    async def snapshot(self) -> dict[str, dict[str, str | int | None]]:
        async with self._lock:
            return {name: asdict(info) for name, info in self._plugins.items()}
