from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from core.logger import get_logger
from core.registry import PluginRegistry

TaskFunction = Callable[[], Awaitable[Any] | Any]
logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class _IntervalTask:
    name: str
    func: TaskFunction
    seconds: int
    plugin_name: str


class KernelScheduler:
    def __init__(self, registry: PluginRegistry) -> None:
        self._registry = registry
        self._definitions: dict[str, _IntervalTask] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._running = False
        self._lock = asyncio.Lock()

    def add_interval_task(
        self,
        name: str,
        func: TaskFunction,
        seconds: int,
        plugin_name: str,
    ) -> None:
        if not name.strip():
            raise ValueError("Task name must not be empty")
        if isinstance(seconds, bool) or not isinstance(seconds, int) or seconds <= 0:
            raise ValueError("Task interval must be a positive integer number of seconds")
        if not callable(func):
            raise TypeError("Interval task must be callable")
        if name in self._definitions:
            raise ValueError(f"An interval task named {name!r} is already registered")
        definition = _IntervalTask(name, func, seconds, plugin_name)
        self._definitions[name] = definition
        if self._running:
            self._tasks[name] = asyncio.create_task(
                self._run_interval(definition),
                name=f"plugin:{plugin_name}:{name}",
            )

    async def start(self) -> None:
        async with self._lock:
            if self._running:
                return
            self._running = True
            for name, definition in self._definitions.items():
                self._tasks[name] = asyncio.create_task(
                    self._run_interval(definition),
                    name=f"plugin:{definition.plugin_name}:{name}",
                )

    async def stop(self) -> None:
        async with self._lock:
            self._running = False
            tasks = tuple(self._tasks.values())
            self._tasks.clear()
            for task in tasks:
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _run_interval(self, definition: _IntervalTask) -> None:
        try:
            while True:
                await asyncio.sleep(definition.seconds)
                try:
                    result = definition.func()
                    if inspect.isawaitable(result):
                        await result
                    await self._registry.record_success(definition.plugin_name)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.exception(
                        "Scheduled task %s failed",
                        definition.name,
                        extra={"module_context": definition.plugin_name},
                    )
                    message = str(exc).strip() or exc.__class__.__name__
                    await self._registry.record_error(
                        definition.plugin_name,
                        f"Фоновая задача «{definition.name}» завершилась с ошибкой: {message[:300]}",
                    )
        except asyncio.CancelledError:
            raise
