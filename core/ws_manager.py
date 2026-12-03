from __future__ import annotations

import asyncio
from typing import Any

from fastapi import WebSocket

from core.logger import get_logger

logger = get_logger(__name__)


class ConnectionManager:
    def __init__(self) -> None:
        self.active_connections: dict[int, list[WebSocket]] = {}
        self._lock = asyncio.Lock()

    async def connect(self, user_id: int, websocket: WebSocket) -> None:
        await websocket.accept()
        async with self._lock:
            self.active_connections.setdefault(user_id, []).append(websocket)

    async def disconnect(self, user_id: int, websocket: WebSocket) -> None:
        async with self._lock:
            self._remove_locked(user_id, websocket)

    async def send_personal(self, user_id: int, message: Any) -> None:
        async with self._lock:
            sockets = tuple(self.active_connections.get(user_id, ()))
        stale = await self._send_many(sockets, message)
        if stale:
            async with self._lock:
                for socket in stale:
                    self._remove_locked(user_id, socket)

    async def send_to_many(self, user_ids: list[int], message: Any) -> None:
        async with self._lock:
            sockets_by_user = {
                user_id: tuple(self.active_connections.get(user_id, ()))
                for user_id in set(user_ids)
            }
        stale_by_user = await asyncio.gather(
            *(
                self._send_many(sockets, message)
                for sockets in sockets_by_user.values()
            )
        )
        async with self._lock:
            for user_id, stale in zip(sockets_by_user, stale_by_user):
                for socket in stale:
                    self._remove_locked(user_id, socket)

    async def broadcast(self, message: Any) -> None:
        async with self._lock:
            sockets_by_user = {
                user_id: tuple(sockets)
                for user_id, sockets in self.active_connections.items()
            }
        stale_by_user = await asyncio.gather(
            *(self._send_many(sockets, message) for sockets in sockets_by_user.values())
        )
        async with self._lock:
            for user_id, stale in zip(sockets_by_user, stale_by_user):
                for socket in stale:
                    self._remove_locked(user_id, socket)

    async def _send_many(
        self, sockets: tuple[WebSocket, ...], message: Any
    ) -> list[WebSocket]:
        results = await asyncio.gather(
            *(self._send_one(socket, message) for socket in sockets),
            return_exceptions=True,
        )
        return [
            socket
            for socket, result in zip(sockets, results)
            if isinstance(result, BaseException) or result is False
        ]

    @staticmethod
    async def _send_one(websocket: WebSocket, message: Any) -> bool:
        try:
            await websocket.send_json(message)
            return True
        except Exception:
            logger.debug("Removing an inactive WebSocket connection", exc_info=True)
            return False

    def _remove_locked(self, user_id: int, websocket: WebSocket) -> None:
        connections = self.active_connections.get(user_id)
        if connections is None:
            return
        try:
            connections.remove(websocket)
        except ValueError:
            return
        if not connections:
            self.active_connections.pop(user_id, None)
