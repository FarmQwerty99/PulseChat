from __future__ import annotations

import logging
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from core.cache import SafeCache
from core.database import get_db
from models import Base, EmailVerification, User
from plugins.auth.router import router as auth_router
from plugins.auth.schemas import CodeRequestResponse
from plugins.auth.service import AuthService


class _FakeEventBus:
    async def emit(self, *_args: object, **_kwargs: object) -> None:
        return None


def _make_settings(
    *,
    env: str = "production",
    smtp_host: str | None = None,
    smtp_port: int = 587,
    smtp_user: str | None = None,
    smtp_password: str | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        env=env,
        secret_key=SecretStr("test-secret-key-for-unit-tests-only-1234567890"),
        smtp_host=smtp_host,
        smtp_port=smtp_port,
        smtp_user=smtp_user,
        smtp_password=SecretStr(smtp_password) if smtp_password is not None else None,
    )


class AuthSecurityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine(
            "sqlite+aiosqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        self.session_factory = async_sessionmaker(
            bind=self.engine,
            class_=AsyncSession,
            expire_on_commit=False,
        )
        self.cache = SafeCache(redis_url=None)
        self.kernel = SimpleNamespace(
            settings=_make_settings(),
            cache=self.cache,
            event_bus=_FakeEventBus(),
            db_session_factory=self.session_factory,
        )

        self.app = FastAPI()
        self.app.state.kernel = self.kernel
        self.app.include_router(auth_router, prefix="/api/auth")

        async def _override_get_db():
            async with self.session_factory() as session:
                yield session

        self.app.dependency_overrides[get_db] = _override_get_db
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://testserver",
        )

    async def asyncTearDown(self) -> None:
        await self.client.aclose()
        await self.engine.dispose()

    def test_code_request_schema_excludes_dev_code(self) -> None:
        self.assertNotIn("dev_code", CodeRequestResponse.model_fields)

    async def test_register_request_code_fails_closed_without_smtp(self) -> None:
        for env in ("local", "production"):
            self.kernel.settings = _make_settings(env=env, smtp_host=None, smtp_user=None)
            response = await self.client.post(
                "/api/auth/register/request-code",
                json={
                    "email": f"user_{env}@example.com",
                    "username": f"user_{env}",
                    "display_name": "Test User",
                    "password": "StrongPassword123",
                },
            )
            self.assertEqual(response.status_code, 503)
            body = response.json()
            self.assertNotIn("dev_code", body)

        async with self.session_factory() as session:
            rows = (await session.scalars(select(EmailVerification))).all()
            self.assertEqual(rows, [])

    async def test_password_reset_fails_closed_without_smtp_and_prevents_enumeration(self) -> None:
        async with self.session_factory() as session:
            session.add(
                User(
                    public_id="100001",
                    username="alice",
                    display_name="Alice",
                    email="alice@example.com",
                    password_hash="hashed",
                )
            )
            await session.commit()

        for env in ("local", "production"):
            self.kernel.settings = _make_settings(env=env, smtp_host=None, smtp_user=None)
            existing_resp = await self.client.post(
                "/api/auth/password/request-code",
                json={"email": "alice@example.com"},
            )
            unknown_resp = await self.client.post(
                "/api/auth/password/request-code",
                json={"email": "nobody@example.com"},
            )
            self.assertEqual(existing_resp.status_code, 503)
            self.assertEqual(unknown_resp.status_code, 503)
            self.assertEqual(existing_resp.json(), unknown_resp.json())
            self.assertNotIn("dev_code", existing_resp.json())

    async def test_smtp_delivery_never_returns_or_logs_verification_code(self) -> None:
        self.kernel.settings = _make_settings(
            env="production",
            smtp_host="smtp.example.com",
            smtp_port=587,
            smtp_user="noreply@example.com",
            smtp_password="smtp-secret-password",
        )
        sent_messages: list[object] = []

        class _FakeSMTP:
            def __init__(self, host: str, port: int, timeout: int = 10) -> None:
                self.host = host
                self.port = port
                self.timeout = timeout
                self.started_tls = False
                self.logged_in: tuple[str, str] | None = None

            def __enter__(self) -> "_FakeSMTP":
                return self

            def __exit__(self, *_exc: object) -> None:
                return None

            def starttls(self, context: object = None) -> None:
                self.started_tls = True

            def login(self, user: str, password: str) -> None:
                self.logged_in = (user, password)

            def send_message(self, message: object) -> None:
                sent_messages.append((self, message))

        auth_logger = logging.getLogger("plugins.auth.service")
        records: list[str] = []

        class _CaptureHandler(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                records.append(record.getMessage())

        handler = _CaptureHandler()
        auth_logger.addHandler(handler)
        try:
            with patch("plugins.auth.service.smtplib.SMTP", _FakeSMTP):
                response = await self.client.post(
                    "/api/auth/register/request-code",
                    json={
                        "email": "bob@example.com",
                        "username": "bob_user",
                        "display_name": "Bob",
                        "password": "StrongPassword123",
                    },
                )
        finally:
            auth_logger.removeHandler(handler)

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["ok"])
        self.assertNotIn("dev_code", body)
        self.assertEqual(len(sent_messages), 1)
        smtp_client, email_msg = sent_messages[0]
        self.assertTrue(smtp_client.started_tls)
        self.assertEqual(smtp_client.logged_in, ("noreply@example.com", "smtp-secret-password"))

        async with self.session_factory() as session:
            verification = await session.scalar(
                select(EmailVerification).where(EmailVerification.email == "bob@example.com")
            )
            self.assertIsNotNone(verification)
            assert verification is not None
            self.assertIn(verification.code, email_msg.get_content())
            for log_line in records:
                self.assertNotIn(verification.code, log_line)


if __name__ == "__main__":
    unittest.main()
