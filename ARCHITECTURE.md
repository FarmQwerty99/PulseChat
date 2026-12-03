# PulseChat Core Kernel 2.0

PulseChat is a FastAPI modular monolith. The core owns shared runtime services and
the application shell; feature code belongs in isolated packages under `plugins/`.
The 2.0 extension interfaces let a plugin register routes, services, hooks,
scheduled work, permissions, browser assets, and UI components during startup.

## Project layout

```text
core/
  cache.py          Redis with local TTL cache fallback
  config.py         Pydantic Settings and environment configuration
  context.py        KernelContext service container passed to plugins
  event_bus.py      Async publish/subscribe notifications
  hooks.py          Ordered, fail-isolated action interception pipeline
  logger.py         Shared structured/contextual logging
  permissions.py    Capability and role registry
  registry.py       Plugin health state and error circuit breaker
  scheduler.py      Plugin-owned interval tasks and graceful shutdown
  ws_manager.py     WebSocket connections and resilient fan-out
plugins/
  <plugin_name>/
    __init__.py
    plugin.py        Preferred router, setup function, and optional title
    static/
      plugin.js      Optional browser ES module
      plugin.css     Optional plugin stylesheet
templates/
  index.html         Core application shell and stable UI slots
static/
  css/core.css       Shared visual tokens and core components
  js/core.js         PulseCore browser API and status monitor
main.py              FastAPI assembly, plugin discovery, lifecycle, core routes
```

## Kernel mechanisms

1. **EventBus** (`core/event_bus.py`) notifies subscribers concurrently. A failed
   handler is logged and recorded against its plugin; other subscribers continue.
2. **HookPipeline** (`core/hooks.py`) runs action interceptors by ascending
   priority (default `100`, stable order for ties). Handlers receive an isolated
   copy of the current context and may mutate it, return a replacement context,
   or return `HookResult(context=..., allowed=False, reason=...)` to block an
   action. Exceptions are reported to `PluginRegistry`; the last valid context
   continues through the pipeline.
3. **SafeCache** (`core/cache.py`) uses Redis when configured and reachable. Any
   Redis failure switches operations to the thread-safe, TTL-aware in-memory
   cache without taking down the application.
4. **ConnectionManager** (`core/ws_manager.py`) manages multiple WebSocket
   connections per user and removes sockets that fail during delivery.
5. **PluginRegistry** (`core/registry.py`) exposes plugin metadata and health.
   Five consecutive errors degrade a plugin; successful operations reset its
   consecutive error count.
6. **KernelScheduler** (`core/scheduler.py`) runs plugin interval tasks after
   startup and cancels/awaits them during application shutdown. Each task
   iteration isolates exceptions and reports failures to the registry.
7. **PermissionRegistry** (`core/permissions.py`) stores permission descriptions,
   owning plugins, and default roles. `superadmin` and explicit custom grants
   authorize a permission; unknown permissions are denied for other roles.
8. **UI Slots** (`templates/index.html` and `static/js/core.js`) provide named,
   orderable mount points. Plugin markup is sanitized before insertion; toast
   notifications, modals, API requests, and WebSockets are exposed through
   `window.PulseCore`.

## Creating a plugin

Create `plugins/<python_package_name>/` with an `__init__.py` and a `plugin.py`.
The package name must be a Python identifier. Export a FastAPI `APIRouter`
called `router`; its routes are mounted at `/api/<plugin_name>`. An optional
module-level string `title` supplies the human-readable display name.

New plugins should define `setup(app, kernel)`. The supplied `KernelContext`
provides `event_bus`, `hooks`, `cache`, `ws_manager`, `registry`, `scheduler`,
`permissions`, and `settings`. `setup` may be synchronous or asynchronous.
Legacy `setup(app, event_bus, cache, registry)` plugins remain supported.
An exception or invalid router marks only that plugin offline.

Example:

```python
from fastapi import APIRouter, FastAPI

router = APIRouter()
title = "Чаты"


async def setup(app: FastAPI, kernel) -> None:
    kernel.permissions.register_permission(
        "chat.send",
        "Отправка сообщений",
        plugin_name="chat",
        default_roles=["member", "superadmin"],
    )
    kernel.hooks.register("chat.before_send", validate_message, plugin_name="chat")
    kernel.scheduler.add_interval_task(
        "cleanup",
        cleanup_expired_messages,
        seconds=60,
        plugin_name="chat",
    )
```

The hook handler receives a context dictionary. It may mutate that dictionary,
return a replacement dictionary, or return a `HookResult` with a modified
context. To deny an action, return, for example,
`HookResult(context=context, allowed=False, reason="Недостаточно прав")`.
Synchronous and asynchronous hook and interval handlers are supported.

Optional browser assets use the fixed names `plugins/<name>/static/plugin.js`
and `plugins/<name>/static/plugin.css`. The status endpoint advertises existing
assets and the browser loads them once per page; a failed asset does not affect
server startup or other plugins.

Available browser slots:

| Slot | Intended use |
| --- | --- |
| `sidebar-header-actions` | Actions beside the conversation list heading |
| `sidebar-tabs` | Conversation filters or navigation tabs |
| `chat-list-container` | Conversation list entries |
| `main-workspace` | Main screen, active conversation, or plugin panel |
| `chat-input-tools` | Message composer tools |
| `modals-root` | Shared modal root |
| `toast-container` | Shared notification root |

Register a component from a plugin module with
`PulseCore.registerSlot("sidebar-tabs", elementOrHtml, { order: 50 })`.
Returned cleanup functions remove a mounted component. Use
`PulseCore.showToast(...)`, `PulseCore.openModal(...)`, `PulseCore.apiFetch(...)`,
and `PulseCore.connectWebSocket(...)` for shared browser services.

## Installed plugin registry

| Plugin | Package | Description |
| --- | --- | --- |
| _No plugins installed yet_ | — | — |
