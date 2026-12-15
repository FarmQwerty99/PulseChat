from __future__ import annotations

import asyncio
import secrets
import smtplib
import ssl
import uuid
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Any, Literal

import bcrypt
import jwt
from fastapi import HTTPException, UploadFile
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from core.context import KernelContext
from core.logger import get_logger
from models import ChatMember,EmailVerification, User
from models.base import utc_now
from plugins.auth.schemas import (
    LoginRequest,
    PasswordResetConfirm,
    ProfileUpdate,
    RegisterCodeRequest,
    RegisterConfirm,
)

logger = get_logger(__name__)
VERIFICATION_TTL = timedelta(minutes=10)
CODE_REQUEST_INTERVAL = 60
USERNAME_COOLDOWN = timedelta(minutes=15)
REMEMBER_TOKEN_TTL = 30 * 24 * 60 * 60
SESSION_TOKEN_TTL = 24 * 60 * 60
MAX_AVATAR_BYTES = 5 * 1024 * 1024
PASSWORD_RESET_MESSAGE = (
    "Если для этого адреса существует аккаунт, код подтверждения отправлен."
)


class AuthService:
    def __init__(self, kernel: KernelContext, session: AsyncSession) -> None:
        self.kernel = kernel
        self.session = session

    async def request_registration_code(
        self,
        payload: RegisterCodeRequest,
    ) -> dict[str, Any]:
        existing_user = await self.session.scalar(
            select(User.id).where(
                (User.email == payload.email) | (User.username == payload.username)
            )
        )
        if existing_user is not None:
            raise HTTPException(
                status_code=409,
                detail="Этот email или имя пользователя уже используются.",
            )
        return await self._issue_code(
            email=str(payload.email),
            purpose="register",
            subject="Подтверждение регистрации PulseChat",
        )

    async def confirm_registration(self, payload: RegisterConfirm) -> tuple[User, str, int]:
        verification = await self._get_valid_code(
            email=str(payload.email),
            code=payload.code,
            purpose="register",
        )
        existing_user = await self.session.scalar(
            select(User.id).where(
                (User.email == payload.email) | (User.username == payload.username)
            )
        )
        if existing_user is not None:
            raise HTTPException(
                status_code=409,
                detail="Этот email или имя пользователя уже используются.",
            )

        password_hash = await self._hash_password(payload.password)
        public_id = await self._new_public_id()
        user = User(
            public_id=public_id,
            username=payload.username,
            display_name=payload.display_name,
            email=str(payload.email),
            password_hash=password_hash,
        )
        verification.is_used = True
        self.session.add(user)
        try:
            await self.session.commit()
        except IntegrityError as exc:
            await self.session.rollback()
            raise HTTPException(
                status_code=409,
                detail="Email или имя пользователя уже зарегистрированы.",
            ) from exc
        await self.session.refresh(user)
        token, expires_in = self._create_token(user, REMEMBER_TOKEN_TTL)
        await self.kernel.event_bus.emit(
            "user.registered",
            {
                "user_id": user.id,
                "username": user.username,
                "display_name": user.display_name,
            },
        )
        return user, token, expires_in

    async def login(self, payload: LoginRequest) -> tuple[User, str, int]:
        login = payload.login.strip().lower()
        username = login.removeprefix("@")
        user = await self.session.scalar(
            select(User).where((User.email == login) | (User.username == username))
        )
        if user is None or not await self._verify_password(
            payload.password,
            user.password_hash,
        ):
            raise HTTPException(status_code=401, detail="Неверный email/никнейм или пароль.")
        if user.is_banned:
            reason = f": {user.ban_reason}" if user.ban_reason else "."
            raise HTTPException(
                status_code=403,
                detail=f"Аккаунт заблокирован{reason}",
            )
        lifetime = REMEMBER_TOKEN_TTL if payload.remember_me else SESSION_TOKEN_TTL
        return user, self._create_token(user, lifetime)[0], lifetime

    async def request_password_code(
        self,
        email: str | None,
        current_user: User | None,
    ) -> dict[str, Any]:
        self._ensure_code_delivery_ready()
        normalized_email = (
            current_user.email
            if current_user is not None
            else (email.strip().lower() if email else None)
        )
        if normalized_email is None:
            raise HTTPException(status_code=422, detail="Укажите email аккаунта.")

        rate_key = f"auth:code-request:reset_password:{normalized_email}"
        if await self.kernel.cache.exists(rate_key):
            raise HTTPException(
                status_code=429,
                detail="Повторно запросить код можно через минуту.",
            )
        await self.kernel.cache.set(rate_key, True, ttl=CODE_REQUEST_INTERVAL)
        user = current_user or await self.session.scalar(
            select(User).where(User.email == normalized_email)
        )
        if user is None:
            return {"ok": True, "message": PASSWORD_RESET_MESSAGE}
        result = await self._issue_code(
            email=user.email,
            purpose="reset_password",
            subject="Сброс пароля PulseChat",
            rate_limit=False,
        )
        result["message"] = PASSWORD_RESET_MESSAGE
        return result

    async def confirm_password_reset(
        self,
        payload: PasswordResetConfirm,
        current_user: User | None,
    ) -> None:
        email = (
            current_user.email
            if current_user is not None
            else (str(payload.email).strip().lower() if payload.email else None)
        )
        if email is None:
            raise HTTPException(status_code=422, detail="Укажите email аккаунта.")
        if current_user is not None and payload.email is not None:
            if str(payload.email).strip().lower() != current_user.email:
                raise HTTPException(status_code=403, detail="Email не совпадает с аккаунтом.")
        user = current_user or await self.session.scalar(
            select(User).where(User.email == email)
        )
        if user is None:
            raise HTTPException(status_code=400, detail="Неверный или просроченный код.")
        verification = await self._get_valid_code(
            email=email,
            code=payload.code,
            purpose="reset_password",
        )
        user.password_hash = await self._hash_password(payload.new_password)
        verification.is_used = True
        await self.session.commit()

    async def update_profile(
        self,
        user: User,
        payload: ProfileUpdate,
    ) -> User:
        
        changes = payload.model_dump(exclude_unset=True)
        new_username = changes.get("username")
        if new_username and new_username != user.username:
            existing_user = await self.session.scalar(
                select(User.id).where(
                    User.username == new_username,
                    User.id != user.id,
                )
            )
            if existing_user is not None:
                raise HTTPException(status_code=409, detail="Это имя пользователя уже занято.")
            if user.username_changed_at is not None:
                last_changed = user.username_changed_at
                if last_changed.tzinfo is None:
                    last_changed = last_changed.replace(tzinfo=timezone.utc)
                remaining = USERNAME_COOLDOWN - (utc_now() - last_changed)
                if remaining.total_seconds() > 0:
                    seconds = max(1, int(remaining.total_seconds()))
                    raise HTTPException(
                        status_code=429,
                        detail={
                            "message": "Имя пользователя можно менять раз в 15 минут.",
                            "remaining_seconds": seconds,
                        },
                    )
            user.username = new_username
            user.username_changed_at = utc_now()

        if "display_name" in changes:
            user.display_name = changes["display_name"]
        if "bio" in changes:
            user.bio = changes["bio"]

        update_values: dict[str, Any] = {}
        if new_username and new_username != user.username:
            update_values["username"] = user.username
            update_values["username_changed_at"] = user.username_changed_at
        if "display_name" in changes:
            update_values["display_name"] = user.display_name
        if "bio" in changes:
            update_values["bio"] = user.bio

        try:
            if update_values:
                await self.session.execute(
                    update(User).where(User.id == user.id).values(**update_values)
                )
            await self.session.commit()
        except IntegrityError as exc:
            await self.session.rollback()
            raise HTTPException(status_code=409, detail="Это имя пользователя уже занято.") from exc

        fresh_user = await self.session.scalar(select(User).where(User.id == user.id))
        assert fresh_user is not None
        await self._broadcast_profile_update(fresh_user)
        return fresh_user
    
    async def upload_avatar(self, user: User, upload: UploadFile) -> User:
        
        filename = upload.filename or ""
        extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        if extension not in {"jpg", "jpeg", "png", "webp"}:
            raise HTTPException(status_code=415, detail="Поддерживаются JPG, PNG и WebP.")
        content = await upload.read(MAX_AVATAR_BYTES + 1)
        if not content:
            raise HTTPException(status_code=400, detail="Файл аватара пуст.")
        if len(content) > MAX_AVATAR_BYTES:
            raise HTTPException(status_code=413, detail="Размер аватара не должен превышать 5 МБ.")
        mime_type, canonical_extension = self._image_type(content)
        if mime_type is None or (
            extension not in {canonical_extension, "jpeg" if canonical_extension == "jpg" else ""}
        ):
            raise HTTPException(status_code=415, detail="Файл не является поддерживаемым изображением.")

        object_key = f"avatars/{user.id}/{uuid.uuid4().hex}.{canonical_extension}"
        avatar_url = await self.kernel.storage.upload_file(
            object_key,
            content,
            mime_type,
        )
        previous_url = user.avatar_url
        try:
            await self.session.execute(
                update(User)
                .where(User.id == user.id)
                .values(avatar_url=avatar_url)
            )
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            try:
                await self.kernel.storage.delete_file(object_key)
            except Exception:
                logger.exception("Could not clean up an orphaned avatar upload")
            raise

        fresh_user = await self.session.scalar(select(User).where(User.id == user.id))
        assert fresh_user is not None
        if previous_url and previous_url.startswith("/media/"):
            previous_key = previous_url.removeprefix("/media/")
            if previous_key != object_key:
                try:
                    await self.kernel.storage.delete_file(previous_key)
                except Exception:
                    logger.exception("Could not remove the previous local avatar")
        await self._broadcast_profile_update(fresh_user)
        return fresh_user

    def _smtp_config(self) -> tuple[str, int, str, str | None] | None:
        smtp_host = (self.kernel.settings.smtp_host or "").strip()
        smtp_user = (self.kernel.settings.smtp_user or "").strip()
        if not smtp_host or not smtp_user:
            return None
        smtp_password = (
            self.kernel.settings.smtp_password.get_secret_value()
            if self.kernel.settings.smtp_password is not None
            else None
        )
        return smtp_host, self.kernel.settings.smtp_port, smtp_user, smtp_password

    def _ensure_code_delivery_ready(self) -> tuple[str, int, str, str | None] | None:
        smtp_config = self._smtp_config()
        if smtp_config is not None:
            return smtp_config
        return None

    async def _issue_code(
        self,
        *,
        email: str,
        purpose: Literal["register", "reset_password"],
        subject: str,
        rate_limit: bool = True,
    ) -> dict[str, Any]:
        smtp_config = self._ensure_code_delivery_ready()
        rate_key = f"auth:code-request:{purpose}:{email}"
        if rate_limit and await self.kernel.cache.exists(rate_key):
            raise HTTPException(
                status_code=429,
                detail="Повторно запросить код можно через минуту.",
            )
        if rate_limit:
            await self.kernel.cache.set(rate_key, True, ttl=CODE_REQUEST_INTERVAL)

        code = f"{secrets.randbelow(1_000_000):06d}"
        await self.session.execute(
            delete(EmailVerification).where(
                EmailVerification.email == email,
                EmailVerification.purpose == purpose,
            )
        )
        self.session.add(
            EmailVerification(
                email=email,
                code=code,
                purpose=purpose,
                expires_at=utc_now() + VERIFICATION_TTL,
                is_used=False,
            )
        )
        dev_code: str | None = None
        if smtp_config is not None:
            await self._send_email_code(email, code, subject, smtp_config=smtp_config)
        else:
            dev_code = code
        await self.session.commit()
        return {
            "ok": True,
            "message": "Код подтверждения отправлен на email.",
            "dev_code": dev_code,
        }

    async def _send_email_code(
        self,
        email: str,
        code: str,
        subject: str,
        *,
        smtp_config: tuple[str, int, str, str | None] | None = None,
    ) -> None:
        resolved = smtp_config if smtp_config is not None else self._smtp_config()
        if resolved is None:
            raise HTTPException(
                status_code=503,
                detail="Отправка писем не настроена. Обратитесь к администратору.",
            )
        smtp_host, smtp_port, smtp_user, smtp_password = resolved

        def send() -> None:
            message = EmailMessage()
            message["Subject"] = subject
            message["From"] = smtp_user
            message["To"] = email
            message.set_content(
                f"Ваш код подтверждения PulseChat: {code}\n"
                "Код действует 10 минут. Если вы не запрашивали его, "
                "просто проигнорируйте это письмо."
            )
            if smtp_port == 465:
                with smtplib.SMTP_SSL(
                    smtp_host,
                    smtp_port,
                    timeout=10,
                    context=ssl.create_default_context(),
                ) as client:
                    if smtp_password:
                        client.login(smtp_user, smtp_password)
                    client.send_message(message)
            else:
                with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as client:
                    if smtp_port != 25:
                        client.starttls(context=ssl.create_default_context())
                    if smtp_password:
                        client.login(smtp_user, smtp_password)
                    client.send_message(message)

        try:
            await asyncio.to_thread(send)
        except Exception as exc:
            logger.exception("Could not send an authentication email")
            raise HTTPException(
                status_code=503,
                detail="Не удалось отправить письмо. Попробуйте позже.",
            ) from exc

    async def _get_valid_code(
        self,
        *,
        email: str,
        code: str,
        purpose: Literal["register", "reset_password"],
    ) -> EmailVerification:
        verification = await self.session.scalar(
            select(EmailVerification)
            .where(
                EmailVerification.email == email,
                EmailVerification.code == code,
                EmailVerification.purpose == purpose,
                EmailVerification.is_used.is_(False),
            )
            .order_by(EmailVerification.id.desc())
            .with_for_update()
        )
        if verification is None:
            raise HTTPException(status_code=400, detail="Неверный или использованный код.")
        expires_at = verification.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at <= utc_now():
            raise HTTPException(status_code=400, detail="Срок действия кода истёк.")
        return verification

    async def _new_public_id(self) -> str:
        for _ in range(20):
            public_id = str(secrets.randbelow(900_000) + 100_000)
            exists = await self.session.scalar(
                select(User.id).where(User.public_id == public_id)
            )
            if exists is None:
                return public_id
        raise HTTPException(
            status_code=503,
            detail="Не удалось зарезервировать публичный ID. Попробуйте ещё раз.",
        )

    def _create_token(self, user: User, lifetime: int) -> tuple[str, int]:
        now = datetime.now(timezone.utc)
        claims = {
            "sub": str(user.id),
            "jti": str(uuid.uuid4()),
            "iat": now,
            "exp": now + timedelta(seconds=lifetime),
        }
        token = jwt.encode(
            claims,
            self.kernel.settings.secret_key.get_secret_value(),
            algorithm="HS256",
        )
        return token, lifetime

    @staticmethod
    async def _hash_password(password: str) -> str:
        raw_password = password.encode("utf-8")
        if len(raw_password) > 72:
            raise HTTPException(
                status_code=422,
                detail="Пароль должен занимать не более 72 байт в кодировке UTF-8.",
            )
        password_hash = await asyncio.to_thread(
            bcrypt.hashpw,
            raw_password,
            bcrypt.gensalt(rounds=12),
        )
        return password_hash.decode("ascii")

    @staticmethod
    async def _verify_password(password: str, password_hash: str) -> bool:
        try:
            return await asyncio.to_thread(
                bcrypt.checkpw,
                password.encode("utf-8"),
                password_hash.encode("ascii"),
            )
        except (ValueError, UnicodeEncodeError):
            return False

    @staticmethod
    def _image_type(content: bytes) -> tuple[str | None, str | None]:
        if content.startswith(b"\xff\xd8\xff"):
            return "image/jpeg", "jpg"
        if content.startswith(b"\x89PNG\r\n\x1a\n"):
            return "image/png", "png"
        if (
            len(content) >= 12
            and content.startswith(b"RIFF")
            and content[8:12] == b"WEBP"
        ):
            return "image/webp", "webp"
        return None, None
    async def _broadcast_profile_update(self, user: User) -> None:
        user_chat_ids = select(ChatMember.chat_id).where(ChatMember.user_id == user.id)
        peer_ids = list(
            (
                await self.session.scalars(
                    select(ChatMember.user_id)
                    .where(ChatMember.chat_id.in_(user_chat_ids))
                    .distinct()
                )
            ).all()
        )
        recipients = list(set(peer_ids) | {user.id})
        cache_keys = [f"chat:list:v1:{uid}" for uid in recipients]
        cache_keys.append(f"auth:user:v2:{user.id}")
        await self.kernel.cache.delete_many(cache_keys)
        await self.kernel.ws_manager.send_to_many(
            recipients,
            {
                "type": "user.profile.updated",
                "user": {
                    "id": user.id,
                    "display_name": user.display_name,
                    "username": user.username,
                    "avatar_url": user.avatar_url,
                },
            },
        )
