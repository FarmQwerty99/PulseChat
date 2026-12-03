from __future__ import annotations

import inspect
import threading
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from core.logger import get_logger
from core.registry import PluginRegistry


@dataclass(slots=True)
class HookResult:
    context: dict[str, Any]
    allowed: bool = True
    reason: str | None = None
    blocked_by: str | None = None


HookHandler = Callable[
    [dict[str, Any]],
    Awaitable[dict[str, Any] | HookResult | None]
    | dict[str, Any]
    | HookResult
    | None,
]
logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class _RegisteredHook:
    priority: int
    order: int
    plugin_name: str
    handler: HookHandler


class HookPipeline:
    def __init__(self, registry: PluginRegistry) -> None:
        self._registry = registry
        self._hooks: dict[str, list[_RegisteredHook]] = defaultdict(list)
        self._lock = threading.RLock()
        self._next_order = 0

    def register(
        self,
        hook_name: str,
        handler: HookHandler,
        plugin_name: str,
        priority: int = 100,
    ) -> None:
        if not hook_name.strip():
            raise ValueError("hook_name must not be empty")
        if not callable(handler):
            raise TypeError("Hook handler must be callable")
        if isinstance(priority, bool) or not isinstance(priority, int):
            raise TypeError("Hook priority must be an integer")
        with self._lock:
            self._hooks[hook_name].append(
                _RegisteredHook(priority, self._next_order, plugin_name, handler)
            )
            self._next_order += 1
            self._hooks[hook_name].sort(key=lambda item: (item.priority, item.order))

    async def execute(self, hook_name: str, context: dict[str, Any]) -> HookResult:
        current_context = dict(context)
        with self._lock:
            handlers = tuple(self._hooks.get(hook_name, ()))

        for hook in handlers:
            handler_context = dict(current_context)
            try:
                result = hook.handler(handler_context)
                if inspect.isawaitable(result):
                    result = await result
            except Exception:
                logger.exception(
                    "Hook handler failed for %s",
                    hook_name,
                    extra={"module_context": hook.plugin_name},
                )
                await self._registry.record_error(
                    hook.plugin_name,
                    f"Обработчик системного хука «{hook_name}» временно недоступен.",
                )
                continue

            await self._registry.record_success(hook.plugin_name)
            if result is None:
                current_context = handler_context
            elif isinstance(result, HookResult):
                current_context = dict(result.context)
                if not result.allowed:
                    return HookResult(
                        allowed=False,
                        context=current_context,
                        reason=result.reason,
                        blocked_by=result.blocked_by or hook.plugin_name,
                    )
            elif isinstance(result, dict):
                current_context = dict(result)
            else:
                logger.error(
                    "Hook handler returned unsupported result type %s",
                    type(result).__name__,
                    extra={"module_context": hook.plugin_name},
                )
                await self._registry.record_error(
                    hook.plugin_name,
                    f"Обработчик системного хука «{hook_name}» вернул неподдерживаемый результат.",
                )

        return HookResult(allowed=True, context=current_context)
