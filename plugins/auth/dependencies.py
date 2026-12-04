from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import jwt
from fastapi import Depends, HTTPException, Request, WebSocket, WebSocketException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.database import get_db
from models import RevokedToken, User
from models.base import utc_now

bearer_scheme = HTTPBearer(auto_error=False)
LAST_SEEN_TTL_SECONDS = 60
ONLINE_TTL_SECONDS = 35
USER_CACHE_TTL_SECONDS = 30
REVOKED_CHECK_TTL_SECONDS = 45


async def _deserialize_user(data: dict[str, Any], session: AsyncSession) -> User:
    last_seen = (
        datetime.fromisoformat(data["last_seen_at"])
        if data.get("last_seen_at")
        else None
    )
    created = (
        datetime.fromisoformat(data["created_at"])
        if data.get("created_at")
        else None
    )
    user = User(
        id=data["id"],
        email=data["email"],
        username=data["username"],
        display_name=data["display_name"],
        avatar_url=data.get("avatar_url"),
        bio=data.get("bio"),
        global_role=data.get("global_role", "user"),
        is_banned=bool(data.get("is_banned", False)),
        ban_reason=data.get("ban_reason"),
        last_seen_at=last_seen,
        created_at=created,
    )
    return await session.merge(user, load=False)

def _serialize_user(user: User) -> dict[str, Any]:
    return {
        "id": user.id,
        "email": user.email,
        "username": user.username,
        "display_name": user.display_name,
        "avatar_url": user.avatar_url,
        "bio": user.bio,
        "global_role": user.global_role,
        "is_banned": user.is_banned,
        "ban_reason": user.ban_reason,
        "last_seen_at": user.last_seen_at.isoformat() if user.last_seen_at else None,
        "created_at": user.created_at.isoformat() if user.created_at else None,
    }


def _deserialize_user(data: dict[str, Any], session: AsyncSession) -> User:
    last_seen = (
        datetime.fromisoformat(data["last_seen_at"])
        if data.get("last_seen_at")
        else None
    )
    created = (
        datetime.fromisoformat(data["created_at"])
        if data.get("created_at")
        else None
    )
    user = User(
        id=data["id"],
        email=data["email"],
        username=data["username"],
        display_name=data["display_name"],
        avatar_url=data.get("avatar_url"),
        bio=data.get("bio"),
        global_role=data.get("global_role", "user"),
        is_banned=bool(data.get("is_banned", False)),
        ban_reason=data.get("ban_reason"),
        last_seen_at=last_seen,
        created_at=created,
    )
    return session.merge(user, load=False)

async def _resolve_user(
    token: str,
    session: AsyncSession,
    cache: Any,
    secret_key: str,
    request: Request | None = None,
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
    if isinstance(cached_user, dict):
        user = await _deserialize_user(cached_user, session)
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
    user_cache_key = f"auth:user:{user_id}"
    cached_user = await cache.get(user_cache_key)
    if isinstance(cached_user, dict):
        user = _deserialize_user(cached_user, session)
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
    if not await cache.exists(last_seen_key):
        user.last_seen_at = utc_now()
        await session.commit()
        await cache.set(user_cache_key, _serialize_user(user), ttl=USER_CACHE_TTL_SECONDS)
        await cache.set(last_seen_key, True, ttl=LAST_SEEN_TTL_SECONDS)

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
        )
    except HTTPException as exc:
        raise WebSocketException(
            code=status.WS_1008_POLICY_VIOLATION,
            reason="Недействительная или отозванная сессия.",
        ) from exc
