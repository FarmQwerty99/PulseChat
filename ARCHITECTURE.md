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
  moderation.py     Reports, evidence snapshots, and audit trail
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
plugins/admin/
  plugin.py          RBAC registration, initial-admin bootstrap, and ban expiry
  router.py          Authenticated reports and moderator/admin API
  service.py         Report review, user moderation, and audit operations
  static/            Report dialog and responsive administration panel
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
| `users` | Public ID, lowercase unique username, display/email/password data, role, ban state and expiry, last-seen and creation timestamps |
| `email_verifications` | Indexed email, six-digit code, registration/reset purpose, expiry and used state |
| `revoked_tokens` | Unique indexed token JTI and expiry for logout revocation |
| `friendships` | Requester/addressee user FKs, pending/accepted/declined status, unique directed pair and timestamps |
| `user_blocks` | Blocker/blocked user FKs, unique directed pair and creation timestamp |
| `chats` | Direct/group/AI-personal type, optional title/description/avatar/owner and timestamps |
| `chat_members` | Chat/user membership, owner/admin/member role, `is_active` and `left_at` soft-leave state, join time and optional last-read message FK |
| `messages` | Chat/sender FKs, sender and message types, text/media/reply metadata, deletion flags and timestamps |
| `moderation_reports` | Reporter/target and optional chat/message FKs, reason/details, immutable message snapshot, status/resolution actor and creation time |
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
| Модерация и администрирование | `plugins/admin/` | Жалобы, RBAC-панель, блокировки пользователей и аудит |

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

When SMTP is not configured, verification and password-reset code requests fail
closed with HTTP `503` (both in local and production environments), and codes
are never returned in API responses or written to logs. See
[SECURITY-REVIEW.md](SECURITY-REVIEW.md).
Other plugins can reuse `get_current_user` and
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
| `GET /api/chat/list` | List a user's chats (with `is_member` status), pinning their owned AI chat first and sorting other chats by latest visible message |
| `POST /api/chat/direct/{target_user_id}` | Find or create a direct chat with another user |
| `POST /api/chat/groups` | Create a group chat with title, optional description, and initial members |
| `PATCH /api/chat/{chat_id}` | Update group title, description, or validated `avatar_url` (`owner` or `admin`) |
| `GET /api/chat/{chat_id}/members` | List active members of a group chat |
| `POST /api/chat/{chat_id}/members` | Add or reactivate group members (`owner` or `admin`) |
| `DELETE /api/chat/{chat_id}/members/{target_user_id}` | Leave group or remove a member (`is_active=False`, `left_at` set, history preserved) |
| `PATCH /api/chat/{chat_id}/members/{target_user_id}/role` | Promote/demote `admin`/`member` (`owner` or `admin`; `owner` and self immutable) |
| `GET /api/chat/{chat_id}/messages` | Return a page of messages visible to the current user (capped at `left_at` for inactive members), with reply excerpts |
| `POST /api/chat/{chat_id}/messages` | Run `before_message_send`, persist text or media, fan out to active members over WebSocket, and publish `message.created` |
| `GET /api/chat/{chat_id}/media` | Return chat media tabs (`media`, `links`, `audio`) filtered by visibility for the current user |
| `POST /api/chat/{chat_id}/clear` | Hide all existing messages in the chat for the current user via `deleted_for_users` (`flag_modified`) |
| `PATCH /api/chat/messages/{message_id}` | Edit the author's text message |
| `DELETE /api/chat/messages/{message_id}?scope=me\|all` | Hide a message for the current user or delete for all (author, or group `owner`/`admin` within role bounds) |
| `WS /api/chat/ws?token=<JWT>` | Receive chat changes; send `chat.typing` and `chat.message.send` events |

WebSocket server events include `chat.message.new`, `chat.message.edited`,
`chat.message.deleted`, `chat.group.created`, `chat.group.updated`,
`chat.group.member_removed`, `chat.typing`, and `chat.error`. Typing state is
stored in the shared cache for three seconds and relayed to active chat
members. When a member leaves or is removed from a group,
`chat.group.member_removed` is sent to active participants (including the
removed user) and chat caches are invalidated before marking `ChatMember.is_active = False`
with `left_at`. Inactive members retain read-only access to messages created at
or before `left_at` (with `is_member=False` on `ChatListItem`), receive no new
messages or group WebSocket events, and receive HTTP `403` on any write or group
management request. Message creation is published on EventBus as `message.created` after the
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

### Admin plugin

`plugins/admin/` mounts its administration API at `/api/admin` and the
authenticated report-creation endpoint at `/api/reports`. It registers
`reports.create` for authenticated user roles, `reports.review`, `users.ban`,
and `audit.read` for moderators and admins, and `users.role` for admins.
`superadmin` inherits the registry's built-in permission bypass. The first
account with the configured `ADMIN_EMAIL` is promoted when no admin exists;
when that setting is absent, user ID `1` is used. The plugin also retries this
bootstrap after `user.registered`.

| Endpoint | Permission | Purpose |
| --- | --- | --- |
| `POST /api/reports` | `reports.create` | Report a user or a message with a durable evidence snapshot |
| `GET /api/admin/overview` | `reports.review` | User, online, pending-report, and ban counts |
| `GET /api/admin/reports?status=pending\|resolved\|dismissed` | `reports.review` | Review reports and evidence |
| `POST /api/admin/reports/{id}/resolve` | `reports.review` | Dismiss, delete a reported message, or ban the reported user |
| `GET /api/admin/users?q=...` | `users.ban` | Search accounts by username, email, or public ID |
| `POST /api/admin/users/{id}/ban` | `users.ban` | Apply a 24-hour, seven-day, or permanent ban |
| `POST /api/admin/users/{id}/unban` | `users.ban` | Remove a ban |
| `PATCH /api/admin/users/{id}/role` | `users.role` | Change a user's role |
| `GET /api/admin/audit?limit=50` | `audit.read` | Read recent moderation actions |

Ban actions close all active WebSocket connections for the target account.
The existing auth dependency rejects subsequent HTTP requests for banned
accounts and includes the ban reason. Expiring bans are cleared by the plugin's
short-interval maintenance task. Every report decision, ban, unban, and role
change is written to `audit_logs`. The admin browser entrypoints add a report
action to other users' messages and a responsive four-tab moderation panel.
The report list returns the newest 200 records for the selected status, with an
untruncated status total for the overview and navigation badge.

This plugin adds `users.banned_until`, `moderation_reports.details`, and
`moderation_reports.message_snapshot`, and makes `moderation_reports.chat_id`
nullable for user-only reports. Existing `open` reports are migrated to
`pending`. Apply the migration before starting an existing database:

```shell
alembic upgrade head
```

### Running PulseChat

For local development, create a private `.env` file in the project root and
set `ENV=local`. `DATABASE_URL`, `REDIS_URL`, SMTP, and Supabase settings are
optional; without `DATABASE_URL`, the app uses `local_pulse.db`. To bootstrap
the server owner by email, set `ADMIN_EMAIL` before first startup or account
registration. Install dependencies and start the development server:

```shell
python -m venv .venv
python -m pip install -r requirements.txt
alembic upgrade head
python -m uvicorn main:app --reload --host 127.0.0.1 --port 8000
```

For production, configure a strong `SECRET_KEY`, `ENV=production`, a
PostgreSQL `DATABASE_URL`, and external Redis; configure Supabase and SMTP if
those services are used. Do not commit `.env` or production credentials.
Apply migrations as a deployment step, then run behind a TLS-terminating
reverse proxy:

```shell
alembic upgrade head
python -m uvicorn main:app --host 0.0.0.0 --port 8000 --workers 1 --proxy-headers
```

Use one application worker with the current in-process WebSocket manager and
scheduler. Multi-worker deployment requires shared WebSocket fan-out and
coordinated background-task execution.


## Current security status (2026-12-17)

Both high-severity issues from the 2026-12-12 review (stored HTML injection in
chat/group/search UI and `dev_code` fallback when SMTP is absent) have been
resolved and covered by regression tests in `tests/`. The 2026-12-16 update
added universal user/group profile drawers (`profile.js`/`profile.css`), chat
clearing (`deleted_for_users` with `flag_modified`), SQLite WAL mode /
`busy_timeout=30000`, and the moderator/admin Inspector GUI. Remaining hardening
items (cookie-based JWT storage, short-lived WebSocket tickets, Compose
credentials, and CSP) are tracked in [SECURITY-REVIEW.md](SECURITY-REVIEW.md).
