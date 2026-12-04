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
  database.py       Async SQLAlchemy engine, session factory, and DB health check
  event_bus.py      Async publish/subscribe notifications
  hooks.py          Ordered, fail-isolated action interception pipeline
  logger.py         Shared structured/contextual logging
  permissions.py    Capability and role registry
  registry.py       Plugin health state and error circuit breaker
  scheduler.py      Plugin-owned interval tasks and graceful shutdown
  storage.py        Supabase Storage with local media fallback
  ws_manager.py     WebSocket connections and resilient fan-out
models/
  base.py           SQLAlchemy DeclarativeBase and naming conventions
  user.py           Users, verification codes, and revoked tokens
  social.py         Friend requests and user blocks
  chat.py           Chats, memberships, and messages
  moderation.py     Reports and audit trail
alembic/
  env.py            Async migration environment
  versions/         Versioned schema revisions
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

## Database and storage

`core/database.py` creates one SQLAlchemy 2.x async engine and an
`async_sessionmaker` exposed as `db_session_factory`. Plugins can inject sessions
with `Depends(get_db)` or use `kernel.db_session_factory`. PostgreSQL URLs
(`postgres://`, `postgresql://`, and other `postgresql+...` driver schemes) are
normalized to `postgresql+asyncpg://`; the asyncpg statement cache is disabled
for compatibility with Supavisor/PgBouncer. When `DATABASE_URL` is absent, the
engine uses `sqlite+aiosqlite:///./local_pulse.db`.

At startup, `init_db()` attempts `Base.metadata.create_all`; a database outage is
reported in system status and does not prevent the application from starting.
`GET /health` runs a real `SELECT 1` database ping and reports its latency and
backend. `get_db()` yields an `AsyncSession`; callers own transaction commits
and rollbacks. Engine connections are disposed during shutdown.

`core/storage.py` uses the `pulse-media` Supabase Storage bucket when both
Supabase credentials are configured. With no credentials and `ENV=local`,
uploads are stored under `local_media/` and served from `/media/...`. Local
storage is deliberately disabled in production. The health endpoint calls
`list_buckets()` for Supabase Storage and reports local fallback explicitly.
Supabase SDK calls that are synchronous are run in worker threads.

Alembic is configured for async PostgreSQL and SQLite in `alembic/env.py`.
`alembic upgrade head` applies versioned schema changes; the initial revision
recognizes a complete schema already created by startup `create_all`. Generate
subsequent revisions with `alembic revision --autogenerate -m "description"`
and review generated operations before applying them. `create_all` creates
missing tables, but does not alter existing columns; use Alembic for schema
changes.

### ORM tables

| Table | Purpose and key fields |
| --- | --- |
| `users` | Public ID, lowercase unique username, display/email/password data, role, ban state, last-seen and creation timestamps |
| `email_verifications` | Indexed email, six-digit code, registration/reset purpose, expiry and used state |
| `revoked_tokens` | Unique indexed token JTI and expiry for logout revocation |
| `friendships` | Requester/addressee user FKs, pending/accepted/declined status, unique directed pair and timestamps |
| `user_blocks` | Blocker/blocked user FKs, unique directed pair and creation timestamp |
| `chats` | Direct/group/AI-personal type, optional title/avatar/owner and timestamps |
| `chat_members` | Chat/user membership, owner/admin/member role, join time and optional last-read message FK |
| `messages` | Chat/sender FKs, sender and message types, text/media/reply metadata, deletion flags and timestamps |
| `moderation_reports` | Reporter/target/chat/message FKs, reason, resolution status/actor and creation time |
| `audit_logs` | Actor FK, action key, JSON target details and creation timestamp |

## Creating a plugin

Create `plugins/<python_package_name>/` with an `__init__.py` and a `plugin.py`.
The package name must be a Python identifier. Export a FastAPI `APIRouter`
called `router`; its routes are mounted at `/api/<plugin_name>`. An optional
module-level string `title` supplies the human-readable display name.

New plugins should define `setup(app, kernel)`. The supplied `KernelContext`
provides `event_bus`, `hooks`, `cache`, `ws_manager`, `registry`, `scheduler`,
`permissions`, `settings`, `db_session_factory`, and `storage`. `setup` may be
synchronous or asynchronous.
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
server startup or other plugins. The auth plugin also supports its existing
`auth.js` and `auth.css` asset names for compatibility with its package layout.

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
| Авторизация и профиль | `plugins/auth/` | Регистрация и вход по email/паролю, JWT-сессии с отзывом токенов, профили, аватары и восстановление пароля |
| Друзья и контакты | `plugins/social/` | Поиск пользователей, заявки и список друзей, WebSocket-уведомления и черный список |
| Чаты | `plugins/chat/` | Личные переписки, история, статусы, редактирование и удаление сообщений, WebSocket-доставка |
| Персональный ИИ | `plugins/ai_bot/` | Изолированный Gemini-ассистент для каждого пользователя и потоковая генерация ответов |
| Медиа | `plugins/media/` | Загрузка медиа, голосовые сообщения, встроенные стикеры и просмотрщик изображений |

### Auth plugin

`plugins/auth/` exports its router and `setup(app, kernel)` through
`plugin.py`; the kernel mounts the endpoints under `/api/auth`. It registers
account-related capabilities and an hourly scheduler task that removes expired
email verification codes and revoked-token records. The browser assets
`static/auth.js` and `static/auth.css` are advertised by `/api/system/status`
and loaded by the kernel without changing the core page for future auth UI
updates.

The API includes:

| Endpoint | Purpose |
| --- | --- |
| `POST /api/auth/register/request-code` | Request a short-lived registration email code |
| `POST /api/auth/register/confirm` | Confirm a code, create the account, and return a JWT |
| `POST /api/auth/login` | Start a 24-hour or 30-day JWT session |
| `POST /api/auth/logout` | Revoke the current JWT in the database and cache |
| `GET /api/auth/me` | Return the authenticated user's profile |
| `PATCH /api/auth/profile` | Update the display name, username, or biography |
| `POST /api/auth/avatar` | Validate and upload a profile image through `StorageService` |
| `POST /api/auth/password/request-code` | Request a password-reset code |
| `POST /api/auth/password/confirm` | Confirm the code and update the password |

In local mode without SMTP, verification codes are logged and returned as
`dev_code` for development. Production requires configured SMTP for code
delivery. Other plugins can reuse `get_current_user` and
`get_current_user_ws` from `plugins.auth.dependencies` to authenticate HTTP and
WebSocket requests.

### Social plugin

`plugins/social/` exports its router and `setup(app, kernel)` through
`plugin.py`; the kernel mounts the API under `/api/social`. It uses the existing
`Friendship` and `UserBlock` tables and does not add schema migrations.
Authenticated HTTP routes use `get_current_user`; its `/ws` endpoint uses
`get_current_user_ws`, refreshes the online TTL while connected, and closes
revoked or expired sessions. Search results contain a public user card, current
online/last-seen state, and the relationship state from the requesting user's
perspective.

| Endpoint | Purpose |
| --- | --- |
| `GET /api/social/search?q=...` | Search by `@username`, `#public_id`, or display name; returns up to 20 non-banned users |
| `GET /api/social/friends` | Return accepted friends plus incoming and outgoing pending requests |
| `POST /api/social/friends/request` | Create a request or accept an existing reciprocal request |
| `POST /api/social/friends/respond` | Accept or decline an incoming request |
| `DELETE /api/social/friends/{user_id}` | Remove a friend or cancel an outgoing request |
| `POST /api/social/block/{user_id}` | Block a user and remove friendship/request rows between the users |
| `DELETE /api/social/block/{user_id}` | Remove the current user's block |
| `GET /api/social/blocked` | List users blocked by the current user |
| `WS /api/social/ws?token=<JWT>` | Receive friend-request and friend-accepted events |

The plugin publishes `social.friend_request_sent` and
`social.friendship_accepted` through `EventBus`; isolated subscribers deliver
`social.friend_request` and `social.friend_accepted` messages through the
connection manager. It registers `before_message_send` at priority `10`.
The hook checks `sender_id` plus `recipient_id` (or resolves the other member
from a `direct` `chat_id`) and returns a denied `HookResult` when either party
has blocked the other. Message plugins should provide these participant fields
or a direct-chat ID in the hook context.

The browser UI mounts a friends action in `sidebar-header-actions`, opens a
single in-place contacts modal, and updates request counts and eight-second
actionable WebSocket toasts. The existing kernel discovers only `plugin.js` and
`plugin.css`, so these small compatibility entrypoints load the requested
`social.js` and `social.css`. `setup()` serves those assets from the plugin's
static directory at `/plugins/social/static/`; no core or `main.py` changes are
needed.

### Chat plugin

`plugins/chat/` mounts its router at `/api/chat` and serves its browser module
through the standard `plugin.js` / `plugin.css` asset entrypoints. Authenticated
HTTP and WebSocket requests reuse `get_current_user` and
`get_current_user_ws`. The plugin does not add database tables; it uses
`chats`, `chat_members`, and `messages`.

| Endpoint | Purpose |
| --- | --- |
| `GET /api/chat/list` | List a user's chats, pinning their owned AI chat first and sorting other chats by latest visible message |
| `POST /api/chat/direct/{target_user_id}` | Find or create a direct chat with another user |
| `GET /api/chat/{chat_id}/messages` | Return a page of messages visible to the current user, with reply excerpts |
| `POST /api/chat/{chat_id}/messages` | Run `before_message_send`, persist text or media, fan out over WebSocket, and publish `message.created` |
| `PATCH /api/chat/messages/{message_id}` | Edit the author's text message |
| `DELETE /api/chat/messages/{message_id}?scope=me\|all` | Hide a message for the current user or delete the author's message for all participants |
| `WS /api/chat/ws?token=<JWT>` | Receive chat changes; send `chat.typing` and `chat.message.send` events |

WebSocket server events include `chat.message.new`, `chat.message.edited`,
`chat.message.deleted`, `chat.typing`, and `chat.error`. Typing state is stored
in the shared cache for three seconds and relayed to the other chat members.
Message creation is published on EventBus as `message.created` after the
database transaction commits; the AI plugin subscribes to this event. Direct
message sends pass participant IDs and `chat_id` to the hook pipeline so the
social plugin can enforce its block list.

The browser plugin renders chat list entries and conversations in the
`chat-list-container` and `main-workspace` slots. It supports optimistic sends,
reply excerpts, edits, deletion scopes, typing indicators, and paginated
history. Its media message payloads accept `message_type` values `text`,
`image`, `video`, `voice`, or `sticker`, plus an optional `media_url`. Social
friend cards call `window.PulseChat.openDirectChat(userId)` to open their
direct chat.

### AI bot plugin

`plugins/ai_bot/` mounts its history endpoint at `/api/ai/clear-history` and
subscribes to `user.registered`, `ai.ensure_chat`, and `message.created`.
Registration and the chat-list compatibility check create an owned
`ai_personal` chat, its sole `ChatMember`, and the welcome message. The AI
plugin verifies `Chat.owner_id` and the single-member invariant before reading
history or generating a reply; Gemini context is limited to the last 15
messages from that chat only.

After a user message commits, `message.created` schedules a background Gemini
stream using `google-genai` and `gemini-2.5-flash`. Clients receive
`ai.stream.start`, `ai.stream.chunk`, and `ai.stream.end`; the complete
assistant response is saved as a `sender_type="ai"` message. If
`GEMINI_API_KEY` is absent or generation fails, the plugin returns a
user-facing fallback rather than disrupting chat delivery. `POST
/api/ai/clear-history` removes only the authenticated user's personal AI chat
messages and broadcasts `ai.history.cleared`.

### Media plugin

`plugins/media/` mounts its authenticated upload endpoint and public sticker
catalog under `/api/media`. It stores uploaded objects through the existing
`kernel.storage.upload_file(...)` interface, which selects local storage in
development or Supabase Storage when configured. Upload names are generated
server-side under `chat_media/{user_id}/`; accepted image, video, and audio
formats are checked against both MIME type and file signature, with per-kind
size limits.

| Endpoint | Purpose |
| --- | --- |
| `POST /api/media/upload` | Validate and store an image, video, or voice recording; returns `media_url`, `message_type`, `file_name`, and `size` |
| `GET /api/media/stickers` | Return the built-in Pulse Reactions pack as offline-ready SVG data URIs |

The browser entrypoints `static/plugin.js` and `static/plugin.css` load the
media controls into the `chat-input-tools` slot. The plugin adds file preview
and drag-and-drop, voice recording and playback, sticker selection, and a
fullscreen image lightbox with zoom, pan, and download controls. Media messages
are sent through the chat plugin, which includes `message_type` and `media_url`
in `before_message_send` hook context and persists them in the existing
`messages.msg_type` and `messages.media_url` columns. No core changes or schema
migrations are required.
