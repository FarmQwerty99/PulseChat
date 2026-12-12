from __future__ import annotations

import unittest
from types import SimpleNamespace

import httpx
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from core.cache import SafeCache
from core.database import _apply_startup_schema_migrations, get_db
from core.hooks import HookPipeline
from core.registry import PluginRegistry
from models import Base, Chat, ChatMember, Message, User
from plugins.auth.dependencies import get_current_user
from plugins.chat.router import router as chat_router


class _FakeEventBus:
    async def emit(self, *_args: object, **_kwargs: object) -> None:
        return None


class _FakeWSManager:
    def __init__(self) -> None:
        self.events: list[tuple[list[int], dict[str, object]]] = []

    async def send_to_many(self, user_ids: list[int], payload: dict[str, object]) -> None:
        self.events.append((list(user_ids), payload))


class ChatRbacTests(unittest.IsolatedAsyncioTestCase):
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
        self.ws_manager = _FakeWSManager()
        self.registry = PluginRegistry()
        self.kernel = SimpleNamespace(
            settings=SimpleNamespace(
                env="local",
                secret_key=SecretStr("test-secret-key-for-unit-tests-only-1234567890"),
            ),
            cache=SafeCache(redis_url=None),
            ws_manager=self.ws_manager,
            registry=self.registry,
            hooks=HookPipeline(self.registry),
            event_bus=_FakeEventBus(),
            db_session_factory=self.session_factory,
        )

        async with self.session_factory() as session:
            self.owner = User(
                public_id="100001",
                username="owner_u",
                display_name="Owner",
                email="owner@example.com",
                password_hash="x",
            )
            self.admin1 = User(
                public_id="100002",
                username="admin1_u",
                display_name="Admin One",
                email="admin1@example.com",
                password_hash="x",
            )
            self.admin2 = User(
                public_id="100003",
                username="admin2_u",
                display_name="Admin Two",
                email="admin2@example.com",
                password_hash="x",
            )
            self.member1 = User(
                public_id="100004",
                username="member1_u",
                display_name="Member One",
                email="member1@example.com",
                password_hash="x",
            )
            self.member2 = User(
                public_id="100005",
                username="member2_u",
                display_name="Member Two",
                email="member2@example.com",
                password_hash="x",
            )
            session.add_all([self.owner, self.admin1, self.admin2, self.member1, self.member2])
            await session.commit()
            for u in (self.owner, self.admin1, self.admin2, self.member1, self.member2):
                await session.refresh(u)

        self.current_user: User = self.owner
        self.app = FastAPI()
        self.app.state.kernel = self.kernel
        self.app.include_router(chat_router, prefix="/api/chat")

        async def _override_get_db():
            async with self.session_factory() as session:
                yield session

        async def _override_current_user() -> User:
            return self.current_user

        self.app.dependency_overrides[get_db] = _override_get_db
        self.app.dependency_overrides[get_current_user] = _override_current_user
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://testserver",
        )

    async def asyncTearDown(self) -> None:
        await self.client.aclose()
        await self.engine.dispose()

    async def _create_group_with_roles(self) -> int:
        self.current_user = self.owner
        response = await self.client.post(
            "/api/chat/groups",
            json={
                "title": "Test Squad",
                "description": "Initial group description",
                "member_ids": [
                    self.admin1.id,
                    self.admin2.id,
                    self.member1.id,
                    self.member2.id,
                ],
            },
        )
        self.assertEqual(response.status_code, 200)
        chat_id = response.json()["chat"]["id"]

        for uid in (self.admin1.id, self.admin2.id):
            prom = await self.client.patch(
                f"/api/chat/{chat_id}/members/{uid}/role",
                json={"role": "admin"},
            )
            self.assertEqual(prom.status_code, 200)
        return chat_id

    async def test_create_group_persists_description(self) -> None:
        self.current_user = self.owner
        response = await self.client.post(
            "/api/chat/groups",
            json={
                "title": "Core Devs",
                "description": "  Backend & security squad  ",
                "member_ids": [self.member1.id],
            },
        )
        self.assertEqual(response.status_code, 200)
        chat = response.json()["chat"]
        self.assertEqual(chat["title"], "Core Devs")
        self.assertEqual(chat["description"], "Backend & security squad")

        async with self.session_factory() as session:
            db_chat = await session.get(Chat, chat["id"])
            self.assertIsNotNone(db_chat)
            assert db_chat is not None
            self.assertEqual(db_chat.description, "Backend & security squad")

    async def test_update_group_validates_avatar_url_and_enforces_roles(self) -> None:
        chat_id = await self._create_group_with_roles()

        self.current_user = self.admin1
        for valid_url in ("/media/chat_media/1/avatar.png", "https://cdn.example.com/group.webp"):
            ok_resp = await self.client.patch(
                f"/api/chat/{chat_id}",
                json={"avatar_url": valid_url},
            )
            self.assertEqual(ok_resp.status_code, 200)
            self.assertEqual(ok_resp.json()["chat"]["avatar_url"], valid_url)

        for invalid_url in (
            "javascript:alert(1)",
            "data:image/svg+xml;base64,PHN2Zz4=",
            "http://example.com/avatar.png",
            "/media/../etc/passwd",
            "/media/",
            "https://",
            "",
        ):
            bad_resp = await self.client.patch(
                f"/api/chat/{chat_id}",
                json={"avatar_url": invalid_url},
            )
            self.assertEqual(bad_resp.status_code, 422, f"Expected 422 for {invalid_url!r}")

        self.current_user = self.member1
        member_resp = await self.client.patch(
            f"/api/chat/{chat_id}",
            json={"title": "Hacked Title", "avatar_url": "/media/chat_media/1/a.png"},
        )
        self.assertEqual(member_resp.status_code, 403)

    async def test_change_group_member_role_rbac(self) -> None:
        chat_id = await self._create_group_with_roles()

        # Member has no management permissions
        self.current_user = self.member1
        for target_id, role in (
            (self.member2.id, "admin"),
            (self.admin1.id, "member"),
            (self.owner.id, "member"),
        ):
            resp = await self.client.patch(
                f"/api/chat/{chat_id}/members/{target_id}/role",
                json={"role": role},
            )
            self.assertEqual(resp.status_code, 403)

        # Admin cannot touch owner or self
        self.current_user = self.admin1
        owner_resp = await self.client.patch(
            f"/api/chat/{chat_id}/members/{self.owner.id}/role",
            json={"role": "member"},
        )
        self.assertEqual(owner_resp.status_code, 403)

        self_resp = await self.client.patch(
            f"/api/chat/{chat_id}/members/{self.admin1.id}/role",
            json={"role": "member"},
        )
        self.assertEqual(self_resp.status_code, 403)

        # Owner cannot change own role either
        self.current_user = self.owner
        owner_self_resp = await self.client.patch(
            f"/api/chat/{chat_id}/members/{self.owner.id}/role",
            json={"role": "admin"},
        )
        self.assertEqual(owner_self_resp.status_code, 403)

        # Admin can promote a member to admin and demote another admin to member
        self.current_user = self.admin1
        promote_resp = await self.client.patch(
            f"/api/chat/{chat_id}/members/{self.member1.id}/role",
            json={"role": "admin"},
        )
        self.assertEqual(promote_resp.status_code, 200)
        roles = {m["user"]["id"]: m["role"] for m in promote_resp.json()["members"]}
        self.assertEqual(roles[self.member1.id], "admin")

        demote_resp = await self.client.patch(
            f"/api/chat/{chat_id}/members/{self.admin2.id}/role",
            json={"role": "member"},
        )
        self.assertEqual(demote_resp.status_code, 200)
        roles = {m["user"]["id"]: m["role"] for m in demote_resp.json()["members"]}
        self.assertEqual(roles[self.admin2.id], "member")

    async def test_remove_group_member_rbac(self) -> None:
        chat_id = await self._create_group_with_roles()

        # Member cannot kick anyone else
        self.current_user = self.member1
        for target_id in (self.owner.id, self.admin1.id, self.member2.id):
            resp = await self.client.delete(f"/api/chat/{chat_id}/members/{target_id}")
            self.assertEqual(resp.status_code, 403)

        # Admin cannot kick owner
        self.current_user = self.admin1
        kick_owner_resp = await self.client.delete(f"/api/chat/{chat_id}/members/{self.owner.id}")
        self.assertEqual(kick_owner_resp.status_code, 403)

        # Admin can kick another admin and a member
        kick_admin_resp = await self.client.delete(f"/api/chat/{chat_id}/members/{self.admin2.id}")
        self.assertEqual(kick_admin_resp.status_code, 200)

        kick_member_resp = await self.client.delete(f"/api/chat/{chat_id}/members/{self.member2.id}")
        self.assertEqual(kick_member_resp.status_code, 200)

        # Owner can kick remaining admin
        self.current_user = self.owner
        owner_kick_resp = await self.client.delete(f"/api/chat/{chat_id}/members/{self.admin1.id}")
        self.assertEqual(owner_kick_resp.status_code, 200)

        # Member can self-leave
        self.current_user = self.member1
        leave_resp = await self.client.delete(f"/api/chat/{chat_id}/members/{self.member1.id}")
        self.assertEqual(leave_resp.status_code, 200)

        async with self.session_factory() as session:
            remaining = (
                await session.scalars(
                    select(ChatMember.user_id).where(
                        ChatMember.chat_id == chat_id,
                        ChatMember.is_active.is_(True),
                    )
                )
            ).all()
            self.assertEqual(remaining, [self.owner.id])

            soft_removed = await session.scalar(
                select(ChatMember).where(
                    ChatMember.chat_id == chat_id,
                    ChatMember.user_id == self.member1.id,
                )
            )
            self.assertIsNotNone(soft_removed)
            assert soft_removed is not None
            self.assertFalse(soft_removed.is_active)
            self.assertIsNotNone(soft_removed.left_at)

    async def test_delete_message_for_all_rbac_in_group(self) -> None:
        chat_id = await self._create_group_with_roles()

        async with self.session_factory() as session:
            owner_msg1 = Message(chat_id=chat_id, sender_id=self.owner.id, sender_type="user", content="owner 1")
            owner_msg2 = Message(chat_id=chat_id, sender_id=self.owner.id, sender_type="user", content="owner 2")
            admin1_msg = Message(chat_id=chat_id, sender_id=self.admin1.id, sender_type="user", content="admin1")
            admin2_msg = Message(chat_id=chat_id, sender_id=self.admin2.id, sender_type="user", content="admin2")
            member1_msg1 = Message(chat_id=chat_id, sender_id=self.member1.id, sender_type="user", content="m1 a")
            member1_msg2 = Message(chat_id=chat_id, sender_id=self.member1.id, sender_type="user", content="m1 b")
            member2_msg = Message(chat_id=chat_id, sender_id=self.member2.id, sender_type="user", content="m2")
            session.add_all(
                [
                    owner_msg1,
                    owner_msg2,
                    admin1_msg,
                    admin2_msg,
                    member1_msg1,
                    member1_msg2,
                    member2_msg,
                ]
            )
            await session.commit()
            for m in (
                owner_msg1,
                owner_msg2,
                admin1_msg,
                admin2_msg,
                member1_msg1,
                member1_msg2,
                member2_msg,
            ):
                await session.refresh(m)

        # Member can only delete own messages, not others'
        self.current_user = self.member1
        for forbidden_id in (owner_msg1.id, admin1_msg.id, member2_msg.id):
            resp = await self.client.delete(f"/api/chat/messages/{forbidden_id}?scope=all")
            self.assertEqual(resp.status_code, 403)
        own_member_resp = await self.client.delete(
            f"/api/chat/messages/{member1_msg1.id}?scope=all"
        )
        self.assertEqual(own_member_resp.status_code, 200)

        # Admin cannot delete owner's message, but can delete own, another admin's, and member's
        self.current_user = self.admin1
        admin_vs_owner = await self.client.delete(
            f"/api/chat/messages/{owner_msg1.id}?scope=all"
        )
        self.assertEqual(admin_vs_owner.status_code, 403)

        for allowed_id in (admin1_msg.id, admin2_msg.id, member2_msg.id):
            resp = await self.client.delete(f"/api/chat/messages/{allowed_id}?scope=all")
            self.assertEqual(resp.status_code, 200)

        # Owner can delete any message (own and members')
        self.current_user = self.owner
        for allowed_id in (owner_msg1.id, owner_msg2.id, member1_msg2.id):
            resp = await self.client.delete(f"/api/chat/messages/{allowed_id}?scope=all")
            self.assertEqual(resp.status_code, 200)

    async def test_kicked_member_keeps_pre_leave_history_and_cannot_write_or_receive_new_events(
        self,
    ) -> None:
        chat_id = await self._create_group_with_roles()

        # Member1 sends a message before removal
        self.current_user = self.member1
        m1_resp = await self.client.post(
            f"/api/chat/{chat_id}/messages",
            json={"content": "Before kick"},
        )
        self.assertEqual(m1_resp.status_code, 200)
        m1_id = m1_resp.json()["id"]

        # Owner kicks member1
        self.ws_manager.events.clear()
        self.current_user = self.owner
        kick_resp = await self.client.delete(f"/api/chat/{chat_id}/members/{self.member1.id}")
        self.assertEqual(kick_resp.status_code, 200)

        # Verify member_removed WS event was sent BEFORE post-kick system message and included member1
        removed_events = [
            (recipients, payload)
            for recipients, payload in self.ws_manager.events
            if payload.get("type") == "chat.group.member_removed"
        ]
        self.assertEqual(len(removed_events), 1)
        self.assertIn(self.member1.id, removed_events[0][0])
        removed_idx = self.ws_manager.events.index(removed_events[0])
        new_msg_events_during_kick = [
            (idx, recipients)
            for idx, (recipients, payload) in enumerate(self.ws_manager.events)
            if payload.get("type") == "chat.message.new"
        ]
        self.assertTrue(all(idx > removed_idx for idx, _ in new_msg_events_during_kick))
        for _, recipients in new_msg_events_during_kick:
            self.assertNotIn(self.member1.id, recipients)

        # Verify soft-leave persisted in DB
        async with self.session_factory() as session:
            m1_row = await session.scalar(
                select(ChatMember).where(
                    ChatMember.chat_id == chat_id,
                    ChatMember.user_id == self.member1.id,
                )
            )
            self.assertIsNotNone(m1_row)
            assert m1_row is not None
            self.assertFalse(m1_row.is_active)
            self.assertIsNotNone(m1_row.left_at)

        # Owner sends a message AFTER kick (without background_tasks -> delivered via _finish_message_delivery or direct DB)
        self.ws_manager.events.clear()
        self.current_user = self.owner
        m2_resp = await self.client.post(
            f"/api/chat/{chat_id}/messages",
            json={"content": "After kick secret"},
        )
        self.assertEqual(m2_resp.status_code, 200)
        # Allow scheduled delivery task to complete if created
        import asyncio

        await asyncio.sleep(0.05)
        for recipients, payload in self.ws_manager.events:
            if payload.get("type") == "chat.message.new":
                self.assertNotIn(self.member1.id, recipients)

        # Kicked member still sees group in list with is_member=False and latest_message capped at left_at
        self.current_user = self.member1
        list_resp = await self.client.get("/api/chat/list")
        self.assertEqual(list_resp.status_code, 200)
        group_entry = next(c for c in list_resp.json()["chats"] if c["id"] == chat_id)
        self.assertFalse(group_entry["is_member"])
        self.assertEqual(group_entry["member_count"], 4)
        self.assertEqual(group_entry["latest_message"]["content"], "Before kick")

        # Kicked member can read history up to left_at, without post-kick messages
        hist_resp = await self.client.get(f"/api/chat/{chat_id}/messages")
        self.assertEqual(hist_resp.status_code, 200)
        contents = [m["content"] for m in hist_resp.json()["messages"]]
        self.assertIn("Before kick", contents)
        self.assertNotIn("After kick secret", contents)

        # All write/management actions by inactive member fail with 403
        self.assertEqual(
            (await self.client.post(f"/api/chat/{chat_id}/messages", json={"content": "nope"})).status_code,
            403,
        )
        self.assertEqual(
            (await self.client.patch(f"/api/chat/{chat_id}", json={"title": "nope"})).status_code,
            403,
        )
        self.assertEqual(
            (await self.client.post(f"/api/chat/{chat_id}/members", json={"user_ids": [self.member2.id]})).status_code,
            403,
        )
        self.assertEqual(
            (await self.client.delete(f"/api/chat/{chat_id}/members/{self.member2.id}")).status_code,
            403,
        )
        self.assertEqual(
            (
                await self.client.patch(
                    f"/api/chat/{chat_id}/members/{self.member2.id}/role",
                    json={"role": "admin"},
                )
            ).status_code,
            403,
        )
        self.assertEqual(
            (await self.client.patch(f"/api/chat/messages/{m1_id}", json={"content": "edit"})).status_code,
            403,
        )
        self.assertEqual(
            (await self.client.delete(f"/api/chat/messages/{m1_id}?scope=all")).status_code,
            403,
        )

        # Re-adding previously kicked member reactivates existing ChatMember cleanly
        self.current_user = self.owner
        readd_resp = await self.client.post(
            f"/api/chat/{chat_id}/members",
            json={"user_ids": [self.member1.id]},
        )
        self.assertEqual(readd_resp.status_code, 200)
        self.assertIn(self.member1.id, [m["user"]["id"] for m in readd_resp.json()["members"]])

    async def test_startup_migration_adds_chat_member_soft_leave_columns_to_existing_sqlite(
        self,
    ) -> None:
        legacy_engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        try:
            async with legacy_engine.begin() as conn:
                await conn.execute(
                    text("CREATE TABLE chats (id INTEGER PRIMARY KEY, type VARCHAR(20))")
                )
                await conn.execute(
                    text(
                        "CREATE TABLE chat_members ("
                        "id INTEGER PRIMARY KEY, "
                        "chat_id INTEGER, "
                        "user_id INTEGER, "
                        "role VARCHAR(16) DEFAULT 'member'"
                        ")"
                    )
                )
                await conn.execute(text("INSERT INTO chats (id, type) VALUES (1, 'group')"))
                await conn.execute(
                    text(
                        "INSERT INTO chat_members (id, chat_id, user_id, role) "
                        "VALUES (1, 1, 10, 'owner')"
                    )
                )
                await _apply_startup_schema_migrations(conn, is_postgresql=False)

                cols = {
                    row[1]
                    for row in (await conn.execute(text("PRAGMA table_info(chat_members)"))).fetchall()
                }
                self.assertIn("is_active", cols)
                self.assertIn("left_at", cols)
                row = (
                    await conn.execute(text("SELECT is_active, left_at FROM chat_members WHERE id = 1"))
                ).one()
                self.assertEqual(row[0], 1)
                self.assertIsNone(row[1])
        finally:
            await legacy_engine.dispose()


if __name__ == "__main__":
    unittest.main()
