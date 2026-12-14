from __future__ import annotations

import logging
import unittest
from contextlib import contextmanager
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


@contextmanager
def _capture_auth_logs():
    auth_logger = logging.getLogger("plugins.auth.service")
    records: list[str] = []

    class _CaptureHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record.getMessage())

    handler = _CaptureHandler()
    auth_logger.addHandler(handler)
    try:
        yield records
    finally:
        auth_logger.removeHandler(handler)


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

    def test_code_request_schema_allows_optional_dev_code_and_excludes_none(self) -> None:
        self.assertIn("dev_code", CodeRequestResponse.model_fields)
        self.assertEqual(
            CodeRequestResponse(message="ok").model_dump(exclude_none=True),
            {"ok": True, "message": "ok"},
        )
        self.assertEqual(
            CodeRequestResponse(message="ok", dev_code="123456").model_dump(exclude_none=True),
            {"ok": True, "message": "ok", "dev_code": "123456"},
        )

    async def test_register_request_code_production_returns_dev_code_without_smtp(self) -> None:
        self.kernel.settings = _make_settings(env="production", smtp_host=None, smtp_user=None)
        with _capture_auth_logs() as log_records:
            response = await self.client.post(
                "/api/auth/register/request-code",
                json={
                    "email": "user_prod@example.com",
                    "username": "user_prod",
                    "display_name": "Prod User",
                    "password": "StrongPassword123",
                },
            )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["ok"])
        self.assertRegex(body["dev_code"], r"^[0-9]{6}$")
        for line in log_records:
            self.assertNotIn(body["dev_code"], line)

    async def test_register_request_code_local_returns_dev_code_without_smtp(self) -> None:
        self.kernel.settings = _make_settings(env="local", smtp_host=None, smtp_user=None)
        with _capture_auth_logs() as log_records:
            response = await self.client.post(
                "/api/auth/register/request-code",
                json={
                    "email": "user_local@example.com",
                    "username": "user_local",
                    "display_name": "Local User",
                    "password": "StrongPassword123",
                },
            )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["ok"])
        self.assertRegex(body["dev_code"], r"^[0-9]{6}$")

        async with self.session_factory() as session:
            verification = await session.scalar(
                select(EmailVerification).where(
                    EmailVerification.email == "user_local@example.com"
                )
            )
            self.assertIsNotNone(verification)
            assert verification is not None
            self.assertEqual(verification.code, body["dev_code"])
            for line in log_records:
                self.assertNotIn(verification.code, line)

    async def test_register_request_code_production_returns_dev_code_without_smtp(self) -> None:
        self.kernel.settings = _make_settings(env="production", smtp_host=None, smtp_user=None)
        with _capture_auth_logs() as log_records:
            response = await self.client.post(
                "/api/auth/register/request-code",
                json={
                    "email": "user_prod@example.com",
                    "username": "user_prod",
                    "display_name": "Prod User",
                    "password": "StrongPassword123",
                },
            )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["ok"])
        self.assertRegex(body["dev_code"], r"^[0-9]{6}$")
        for line in log_records:
            self.assertNotIn(body["dev_code"], line)

    async def test_password_reset_production_returns_dev_code_without_smtp_and_prevents_enumeration(self) -> None:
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

        self.kernel.settings = _make_settings(env="production", smtp_host=None, smtp_user=None)
        with _capture_auth_logs() as log_records:
            existing_resp = await self.client.post(
                "/api/auth/password/request-code",
                json={"email": "alice@example.com"},
            )
            unknown_resp = await self.client.post(
                "/api/auth/password/request-code",
                json={"email": "nobody@example.com"},
            )
        self.assertEqual(existing_resp.status_code, 200)
        self.assertRegex(existing_resp.json()["dev_code"], r"^[0-9]{6}$")
        self.assertEqual(unknown_resp.status_code, 200)
        self.assertNotIn("dev_code", unknown_resp.json())
        for line in log_records:
            self.assertNotIn(existing_resp.json()["dev_code"], line)

    async def test_password_reset_local_returns_dev_code_without_smtp(self) -> None:
        async with self.session_factory() as session:
            session.add(
                User(
                    public_id="100002",
                    username="charlie",
                    display_name="Charlie",
                    email="charlie@example.com",
                    password_hash="hashed",
                )
            )
            await session.commit()

        self.kernel.settings = _make_settings(env="local", smtp_host=None, smtp_user=None)
        with _capture_auth_logs() as log_records:
            existing_resp = await self.client.post(
                "/api/auth/password/request-code",
                json={"email": "charlie@example.com"},
            )
            unknown_resp = await self.client.post(
                "/api/auth/password/request-code",
                json={"email": "nobody@example.com"},
            )
        self.assertEqual(existing_resp.status_code, 200)
        self.assertRegex(existing_resp.json()["dev_code"], r"^[0-9]{6}$")
        self.assertEqual(unknown_resp.status_code, 200)
        self.assertNotIn("dev_code", unknown_resp.json())
        for line in log_records:
            self.assertNotIn(existing_resp.json()["dev_code"], line)

    async def test_smtp_delivery_never_returns_or_logs_verification_code(self) -> None:
        for env in ("local", "production"):
            self.kernel.settings = _make_settings(
                env=env,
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

            email = f"bob_{env}@example.com"
            with _capture_auth_logs() as log_records, patch(
                "plugins.auth.service.smtplib.SMTP", _FakeSMTP
            ):
                response = await self.client.post(
                    "/api/auth/register/request-code",
                    json={
                        "email": email,
                        "username": f"bob_{env}",
                        "display_name": "Bob",
                        "password": "StrongPassword123",
                    },
                )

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
                    select(EmailVerification).where(EmailVerification.email == email)
                )
                self.assertIsNotNone(verification)
                assert verification is not None
                self.assertIn(verification.code, email_msg.get_content())
                for log_line in log_records:
                    self.assertNotIn(verification.code, log_line)


if __name__ == "__main__":
    unittest.main()
