from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, File, Request, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from core.database import get_db
from models import RevokedToken, User
from plugins.auth.dependencies import get_current_user, get_optional_current_user
from plugins.auth.schemas import (
    CodeRequestResponse,
    LoginRequest,
    MessageResponse,
    PasswordCodeRequest,
    PasswordResetConfirm,
    ProfileUpdate,
    RegisterCodeRequest,
    RegisterConfirm,
    TokenResponse,
    UserResponse,
)
from plugins.auth.service import AuthService

router = APIRouter()


def _kernel(request: Request) -> Any:
    return request.app.state.kernel


def _token_response(user: User, token: str, expires_in: int) -> TokenResponse:
    return TokenResponse(
        access_token=token,
        expires_in=expires_in,
        user=UserResponse.model_validate(user),
    )


@router.post(
    "/register/request-code",
    response_model=CodeRequestResponse,
    response_model_exclude_none=True,
)
async def request_registration_code(
    payload: RegisterCodeRequest,
    request: Request,
    session: AsyncSession = Depends(get_db),
) -> CodeRequestResponse:
    result = await AuthService(_kernel(request), session).request_registration_code(payload)
    return CodeRequestResponse(**result)


@router.post("/register/confirm", response_model=TokenResponse)
async def confirm_registration(
    payload: RegisterConfirm,
    request: Request,
    session: AsyncSession = Depends(get_db),
) -> TokenResponse:
    user, token, expires_in = await AuthService(
        _kernel(request),
        session,
    ).confirm_registration(payload)
    return _token_response(user, token, expires_in)


@router.post("/login", response_model=TokenResponse)
async def login(
    payload: LoginRequest,
    request: Request,
    session: AsyncSession = Depends(get_db),
) -> TokenResponse:
    user, token, expires_in = await AuthService(_kernel(request), session).login(payload)
    return _token_response(user, token, expires_in)


@router.post("/logout", response_model=MessageResponse)
async def logout(
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> MessageResponse:
    claims: dict[str, Any] = request.state.auth_token_payload
    token_id = str(claims["jti"])
    expires_at = datetime.fromtimestamp(float(claims["exp"]), timezone.utc)
    session.add(RevokedToken(jti=token_id, expires_at=expires_at))
    await session.commit()
    remaining = max(0, int(expires_at.timestamp() - datetime.now(timezone.utc).timestamp()))
    if remaining:
        await request.app.state.kernel.cache.set(
            f"auth:revoked:{token_id}",
            True,
            ttl=remaining,
        )
    await request.app.state.kernel.cache.delete(f"online:user:{user.id}")
    return MessageResponse(message="Вы вышли из аккаунта.")


@router.get("/me", response_model=UserResponse)
async def get_me(user: User = Depends(get_current_user)) -> UserResponse:
    return UserResponse.model_validate(user)


@router.patch("/profile", response_model=UserResponse)
async def update_profile(
    payload: ProfileUpdate,
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> UserResponse:
    updated_user = await AuthService(_kernel(request), session).update_profile(user, payload)
    return UserResponse.model_validate(updated_user)


@router.post("/avatar", response_model=UserResponse)
async def upload_avatar(
    request: Request,
    file: UploadFile = File(...),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> UserResponse:
    updated_user = await AuthService(_kernel(request), session).upload_avatar(user, file)
    return UserResponse.model_validate(updated_user)


@router.post(
    "/password/request-code",
    response_model=CodeRequestResponse,
    response_model_exclude_none=True,
)
async def request_password_code(
    payload: PasswordCodeRequest,
    request: Request,
    user: User | None = Depends(get_optional_current_user),
    session: AsyncSession = Depends(get_db),
) -> CodeRequestResponse:
    result = await AuthService(_kernel(request), session).request_password_code(
        str(payload.email) if payload.email is not None else None,
        user,
    )
    return CodeRequestResponse(**result)


@router.post("/password/confirm", response_model=MessageResponse)
async def confirm_password_reset(
    payload: PasswordResetConfirm,
    request: Request,
    user: User | None = Depends(get_optional_current_user),
    session: AsyncSession = Depends(get_db),
) -> MessageResponse:
    await AuthService(_kernel(request), session).confirm_password_reset(payload, user)
    return MessageResponse(message="Пароль обновлён.")

