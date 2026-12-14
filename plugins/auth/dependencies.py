from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

import jwt
from fastapi import Depends, HTTPException, Request, WebSocket, WebSocketException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from core.context import KernelContext
from core.database import get_db
from core.logger import get_logger
from models import RevokedToken, User
from models.base import utc_now

logger = get_logger(__name__)
_LAST_SEEN_TASKS: set[asyncio.Task[None]] = set()
bearer_scheme = HTTPBearer(auto_error=False)
LAST_SEEN_TTL_SECONDS = 60
ONLINE_TTL_SECONDS = 35
USER_CACHE_TTL_SECONDS = 30
REVOKED_CHECK_TTL_SECONDS = 45


async def _persist_last_seen(
    kernel: KernelContext,
    user_id: int,
    last_seen_at: datetime,
) -> None:
    try:
        async with kernel.db_session_factory() as session:
            await session.execute(
                update(User).where(User.id == user_id).values(last_seen_at=last_seen_at)
            )
            await session.commit()
        user_cache_key = f"auth:user:v2:{user_id}"
        cached_user = await kernel.cache.get(user_cache_key)
        if isinstance(cached_user, dict):
            cached_user["last_seen_at"] = last_seen_at.isoformat()
            await kernel.cache.set(
                user_cache_key,
                cached_user,
                ttl=USER_CACHE_TTL_SECONDS,
            )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.exception("Could not update last_seen_at", extra={"user_id": user_id})
        try:
            await kernel.registry.record_error("auth", str(exc), title="Авторизация")
        except Exception:
            logger.exception(
                "Could not report last_seen_at failure",
                extra={"user_id": user_id},
            )


def _schedule_last_seen_update(
    kernel: KernelContext,
    user_id: int,
    last_seen_at: datetime,
) -> None:
    task = asyncio.create_task(
        _persist_last_seen(kernel, user_id, last_seen_at),
        name=f"auth-last-seen-{user_id}",
    )
    _LAST_SEEN_TASKS.add(task)
    task.add_done_callback(_LAST_SEEN_TASKS.discard)


def _serialize_user(user: User) -> dict[str, Any]:
    data: dict[str, Any] = {}
    for col in User.__table__.columns:
        val = getattr(user, col.name)
        if isinstance(val, datetime):
            data[col.name] = val.isoformat()
        else:
            data[col.name] = val
    return data


def _deserialize_user(data: dict[str, Any]) -> User:
    kwargs: dict[str, Any] = {}
    for col in User.__table__.columns:
        if col.name not in data:
            continue
        val = data[col.name]
        if val is not None and isinstance(val, str) and "DateTime" in type(col.type).__name__:
            val = datetime.fromisoformat(val)
        kwargs[col.name] = val
    return User(**kwargs)
async def _resolve_user(
    token: str,
    session: AsyncSession,
    cache: Any,
    secret_key: str,
    request: Request | None = None,
    kernel: KernelContext | None = None,
) -> User:
    try:
        claims = jwt.decode(
            token,
            secret_key,
            algorithms=["HS256"],
            options={"require": ["exp", "iat", "jti", "sub"]},
        )
    except jwt.InvalidTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Токен недействителен или срок его действия истёк.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    token_id = claims.get("jti")
    subject = claims.get("sub")
    if not isinstance(token_id, str) or not isinstance(subject, str) or not subject.isdigit():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Некорректный токен авторизации.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    revoked_cache_key = f"auth:revoked:{token_id}"
    if await cache.exists(revoked_cache_key):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Сессия завершена.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    revoked_ok_key = f"auth:revoked-ok:{token_id}"
    if not await cache.exists(revoked_ok_key):
        revoked = await session.scalar(
            select(RevokedToken.id).where(RevokedToken.jti == token_id)
        )
        if revoked is not None:
            remaining = max(0, int(float(claims["exp"]) - datetime.now(timezone.utc).timestamp()))
            if remaining:
                await cache.set(revoked_cache_key, True, ttl=remaining)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Сессия завершена.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        await cache.set(revoked_ok_key, True, ttl=REVOKED_CHECK_TTL_SECONDS)

    user_id = int(subject)
    user_cache_key = f"auth:user:v2:{user_id}"
    cached_user = await cache.get(user_cache_key)
    if isinstance(cached_user, dict):
        user = await session.merge(_deserialize_user(cached_user), load=False)
    else:
        user = await session.get(User, user_id)
        if user is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Пользователь не найден.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        await cache.set(user_cache_key, _serialize_user(user), ttl=USER_CACHE_TTL_SECONDS)

    if user.is_banned:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Аккаунт заблокирован{': ' + user.ban_reason if user.ban_reason else '.'}",
        )

    await cache.set(f"online:user:{user.id}", True, ttl=ONLINE_TTL_SECONDS)
    last_seen_key = f"auth:last-seen:{user.id}"
    kernel_context = kernel or (
        request.app.state.kernel if request is not None else None
    )
    if kernel_context is not None and await cache.set_if_absent(
        last_seen_key,
        True,
        ttl=LAST_SEEN_TTL_SECONDS,
    ):
        now = utc_now()
        user.last_seen_at = now
        _schedule_last_seen_update(kernel_context, user.id, now)

    if request is not None:
        request.state.auth_token_payload = claims
    return user

async def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    session: AsyncSession = Depends(get_db),
) -> User:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Требуется авторизация.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    kernel = request.app.state.kernel
    return await _resolve_user(
        credentials.credentials,
        session,
        kernel.cache,
        kernel.settings.secret_key.get_secret_value(),
        request=request,
        kernel=kernel,
    )


async def get_optional_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    session: AsyncSession = Depends(get_db),
) -> User | None:
    if credentials is None:
        return None
    if credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Некорректная схема авторизации.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    kernel = request.app.state.kernel
    return await _resolve_user(
        credentials.credentials,
        session,
        kernel.cache,
        kernel.settings.secret_key.get_secret_value(),
        request=request,
        kernel=kernel,
    )


async def get_current_user_ws(
    websocket: WebSocket,
    session: AsyncSession = Depends(get_db),
) -> User:
    authorization = websocket.headers.get("authorization", "")
    token = websocket.query_params.get("token")
    if not token and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    if not token:
        raise WebSocketException(
            code=status.WS_1008_POLICY_VIOLATION,
            reason="Требуется авторизация.",
        )
    try:
        return await _resolve_user(
            token,
            session,
            websocket.app.state.kernel.cache,
            websocket.app.state.kernel.settings.secret_key.get_secret_value(),
            kernel=websocket.app.state.kernel,
        )
    except HTTPException as exc:
        raise WebSocketException(
            code=status.WS_1008_POLICY_VIOLATION,
            reason="Недействительная или отозванная сессия.",
        ) from exc
