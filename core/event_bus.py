from __future__ import annotations

import asyncio
import inspect
from collections import defaultdict
from collections.abc import Awaitable, Callable
from typing import Any

from core.logger import get_logger
from core.registry import PluginRegistry

EventHandler = Callable[[dict[str, Any]], Awaitable[None] | None]
logger = get_logger(__name__)


class EventBus:
    def __init__(self, registry: PluginRegistry) -> None:
        self._registry = registry
        self._subscribers: dict[str, list[tuple[str, EventHandler]]] = defaultdict(list)
        self._lock = asyncio.Lock()

    async def subscribe(
        self, event_name: str, handler: EventHandler, plugin_name: str
    ) -> None:
        async with self._lock:
            self._subscribers[event_name].append((plugin_name, handler))

    async def emit(self, event_name: str, payload: dict[str, Any]) -> None:
        async with self._lock:
            subscribers = tuple(self._subscribers.get(event_name, ()))
        if not subscribers:
            return

        results = await asyncio.gather(
            *(self._invoke(handler, payload) for _, handler in subscribers),
            return_exceptions=True,
        )
        plugin_errors: dict[str, BaseException] = {}
        successful_plugins: set[str] = set()
        for (plugin_name, _), result in zip(subscribers, results):
            if isinstance(result, BaseException):
                plugin_errors[plugin_name] = result
            else:
                successful_plugins.add(plugin_name)
        for plugin_name, error in plugin_errors.items():
            logger.error(
                "Event handler failed for event %s",
                event_name,
                exc_info=(type(error), error, error.__traceback__),
                extra={"module_context": plugin_name},
            )
            await self._registry.record_error(
                plugin_name,
                "Обработчик события временно недоступен.",
            )
        for plugin_name in successful_plugins - plugin_errors.keys():
            await self._registry.record_success(plugin_name)

    @staticmethod
    async def _invoke(handler: EventHandler, payload: dict[str, Any]) -> None:
        result = handler(payload)
        if inspect.isawaitable(result):
            await result
