from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterable, Literal

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.context import KernelContext
from models import Chat, ChatMember, Message, User, UserBlock
from plugins.chat.schemas import (
    ChatListItem,
    MessagePage,
    MessageResponse,
    ReplySummary,
    UserSummary,
)

DELETED_MESSAGE_TEXT = "Это сообщение удалено."
CHAT_LIST_CACHE_TTL_SECONDS = 20


def _utc_datetime(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def online_status(user: User, online: bool, now: datetime | None = None) -> str:
    if online:
        return "в сети"
    current = _utc_datetime(now or datetime.now(timezone.utc))
    last_seen = _utc_datetime(user.last_seen_at)
    elapsed = max(0, int((current - last_seen).total_seconds()))
    if elapsed < 60:
        return "был(а) менее минуты назад"
    if elapsed < 3600:
        minutes = elapsed // 60
        return f"был(а) {minutes} мин. назад"
    if current.date() == last_seen.date():
        return f"был(а) сегодня в {last_seen.strftime('%H:%M')}"
    return f"был(а) {last_seen.strftime('%d.%m.%Y')}"


class ChatService:
    def __init__(
        self,
        kernel: KernelContext,
        session: AsyncSession,
        user: User,
    ) -> None:
        self.kernel = kernel
        self.session = session
        self.user = user

    @staticmethod
    def _chat_list_cache_key(user_id: int) -> str:
        return f"chat:list:v1:{user_id}"

    async def _cache_chat_list(
        self,
        chats: list[ChatListItem],
    ) -> list[ChatListItem]:
        await self.kernel.cache.set(
            self._chat_list_cache_key(self.user.id),
            [chat.model_dump(mode="json") for chat in chats],
            ttl=CHAT_LIST_CACHE_TTL_SECONDS,
        )
        return chats

    async def _invalidate_chat_lists(self, user_ids: Iterable[int]) -> None:
        for user_id in set(user_ids):
            await self.kernel.cache.delete(self._chat_list_cache_key(user_id))

    async def get_chat(self, chat_id: int) -> Chat:
        chat = await self.session.get(Chat, chat_id)
        if chat is None:
            raise HTTPException(status_code=404, detail="Чат не найден.")
        if chat.type == "ai_personal":
            if chat.owner_id != self.user.id:
                raise HTTPException(status_code=404, detail="Чат не найден.")
            member_ids = list(
                (
                    await self.session.scalars(
                        select(ChatMember.user_id).where(ChatMember.chat_id == chat.id)
                    )
                ).all()
            )
            if member_ids != [self.user.id]:
                raise HTTPException(status_code=404, detail="Чат не найден.")
        else:
            member = await self.session.scalar(
                select(ChatMember.id).where(
                    ChatMember.chat_id == chat.id,
                    ChatMember.user_id == self.user.id,
                )
            )
            if member is None:
                raise HTTPException(status_code=403, detail="Нет доступа к этому чату.")
        return chat

    async def list_chats(self) -> list[ChatListItem]:
        await self.kernel.event_bus.emit(
            "ai.ensure_chat",
            {"user_id": self.user.id},
        )
        cache_key = self._chat_list_cache_key(self.user.id)
        cached = await self.kernel.cache.get(cache_key)
        if isinstance(cached, list):
            try:
                return [ChatListItem.model_validate(item) for item in cached]
            except ValidationError:
                await self.kernel.cache.delete(cache_key)

        memberships = list(
            (
                await self.session.scalars(
                    select(ChatMember)
                    .join(Chat, Chat.id == ChatMember.chat_id)
                    .where(ChatMember.user_id == self.user.id)
                )
            ).all()
        )
        chat_ids = list(dict.fromkeys(member.chat_id for member in memberships))
        if not chat_ids:
            return await self._cache_chat_list([])
        chats = list(
            (
                await self.session.scalars(
                    select(Chat).where(Chat.id.in_(chat_ids))
                )
            ).all()
        )
        chats = [
            chat
            for chat in chats
            if chat.type != "ai_personal" or chat.owner_id == self.user.id
        ]
        chat_ids = [chat.id for chat in chats]
        if not chat_ids:
            return await self._cache_chat_list([])
        users_by_id = await self._chat_users(chats)
        messages = list(
            (
                await self.session.scalars(
                    select(Message)
                    .where(Message.chat_id.in_(chat_ids))
                    .order_by(Message.created_at.desc(), Message.id.desc())
                )
            ).all()
        )
        latest_by_chat: dict[int, Message] = {}
        for message in messages:
            if message.is_deleted_for_all:
                continue
            if self.user.id in (message.deleted_for_users or []):
                continue
            latest_by_chat.setdefault(message.chat_id, message)

        items: list[ChatListItem] = []
        for chat in chats:
            peer: User | None = None
            online = False
            if chat.type == "direct":
                peer = users_by_id.get(chat.id)
                if peer is not None:
                    online = await self.kernel.cache.exists(f"online:user:{peer.id}")
            items.append(
                ChatListItem(
                    id=chat.id,
                    type=chat.type,
                    title=chat.title,
                    avatar_url=chat.avatar_url,
                    owner_id=chat.owner_id,
                    peer=(
                        UserSummary(
                            id=peer.id,
                            display_name=peer.display_name,
                            username=peer.username,
                            avatar_url=peer.avatar_url,
                        )
                        if peer is not None
                        else None
                    ),
                    online=online,
                    online_status=online_status(peer, online) if peer else None,
                    latest_message=(
                        await self.serialize_message(latest_by_chat[chat.id])
                        if chat.id in latest_by_chat
                        else None
                    ),
                    updated_at=chat.updated_at,
                )
            )
        items.sort(
            key=lambda item: (
                item.type != "ai_personal",
                -(
                    _utc_datetime(item.latest_message.created_at).timestamp()
                    if item.latest_message
                    else _utc_datetime(item.updated_at).timestamp()
                ),
                item.id,
            )
        )
        return await self._cache_chat_list(items)

    async def _chat_users(self, chats: list[Chat]) -> dict[int, User]:
        direct_chat_ids = [chat.id for chat in chats if chat.type == "direct"]
        if not direct_chat_ids:
            return {}
        member_rows = (
            await self.session.execute(
                select(ChatMember.chat_id, User)
                .join(User, User.id == ChatMember.user_id)
                .where(
                    ChatMember.chat_id.in_(direct_chat_ids),
                    ChatMember.user_id != self.user.id,
                )
            )
        ).all()
        return {chat_id: user for chat_id, user in member_rows}

    async def create_direct(self, target_user_id: int) -> ChatListItem:
        if target_user_id == self.user.id:
            raise HTTPException(status_code=400, detail="Нельзя открыть чат с самим собой.")
        target = await self.session.get(User, target_user_id)
        if target is None or target.is_banned:
            raise HTTPException(status_code=404, detail="Пользователь не найден.")
        block_exists = await self.session.scalar(
            select(UserBlock.id)
            .where(
                or_(
                    and_(
                        UserBlock.blocker_id == self.user.id,
                        UserBlock.blocked_id == target_user_id,
                    ),
                    and_(
                        UserBlock.blocker_id == target_user_id,
                        UserBlock.blocked_id == self.user.id,
                    ),
                )
            )
            .limit(1)
        )
        if block_exists is not None:
            raise HTTPException(status_code=403, detail="Чат недоступен из-за настроек приватности.")

        matching_chat_ids = (
            select(ChatMember.chat_id)
            .where(
                ChatMember.user_id == self.user.id,
                ChatMember.chat_id.in_(
                    select(ChatMember.chat_id).where(ChatMember.user_id == target_user_id)
                ),
            )
        )
        existing = await self.session.scalar(
            select(Chat)
            .where(Chat.id.in_(matching_chat_ids), Chat.type == "direct")
            .order_by(Chat.id)
            .limit(1)
        )
        if existing is None:
            existing = Chat(type="direct", owner_id=self.user.id)
            self.session.add(existing)
            await self.session.flush()
            self.session.add_all(
                [
                    ChatMember(chat_id=existing.id, user_id=self.user.id),
                    ChatMember(chat_id=existing.id, user_id=target_user_id),
                ]
            )
            await self.session.commit()
            await self.session.refresh(existing)
            await self._invalidate_chat_lists((self.user.id, target_user_id))
        online = await self.kernel.cache.exists(f"online:user:{target.id}")
        return ChatListItem(
            id=existing.id,
            type="direct",
            title=existing.title,
            avatar_url=existing.avatar_url,
            owner_id=existing.owner_id,
            peer=UserSummary(
                id=target.id,
                display_name=target.display_name,
                username=target.username,
                avatar_url=target.avatar_url,
            ),
            online=online,
            online_status=online_status(target, online),
            updated_at=existing.updated_at,
        )

    async def messages(
        self,
        chat_id: int,
        before_id: int | None,
        limit: int,
    ) -> MessagePage:
        await self.get_chat(chat_id)
        statement = select(Message).where(Message.chat_id == chat_id)
        if before_id is not None:
            statement = statement.where(Message.id < before_id)
        selected: list[Message] = []
        cursor = before_id
        has_more = False
        while len(selected) <= limit:
            batch_statement = statement.order_by(Message.id.desc()).limit(limit + 1)
            if cursor is not None:
                batch_statement = batch_statement.where(Message.id < cursor)
            batch = list((await self.session.scalars(batch_statement)).all())
            if not batch:
                break
            cursor = batch[-1].id
            selected.extend(
                message
                for message in batch
                if self.user.id not in (message.deleted_for_users or [])
            )
            if len(selected) > limit:
                has_more = True
                break
            if len(batch) < limit + 1:
                break
        selected = selected[:limit]
        selected.reverse()
        return MessagePage(
            messages=[await self.serialize_message(message) for message in selected],
            has_more=has_more,
        )

    async def send_message(
        self,
        chat_id: int,
        content: str,
        message_type: Literal["text", "image", "video", "voice", "sticker"] = "text",
        media_url: str | None = None,
        reply_to_id: int | None = None,
    ) -> MessageResponse:
        chat = await self.get_chat(chat_id)
        clean_content = content.strip()
        if message_type == "text":
            if not clean_content:
                raise HTTPException(status_code=422, detail="Сообщение не может быть пустым.")
            if media_url is not None:
                raise HTTPException(
                    status_code=422,
                    detail="Текстовое сообщение не может содержать медиафайл.",
                )
        elif not media_url:
            raise HTTPException(status_code=422, detail="Для медиа-сообщения требуется файл.")
        elif message_type == "sticker":
            if not media_url.startswith("data:image/svg+xml;base64,"):
                raise HTTPException(status_code=422, detail="Недопустимый формат стикера.")
        elif not (
            media_url.startswith("/media/")
            or media_url.startswith("https://")
        ):
            raise HTTPException(status_code=422, detail="Недопустимая ссылка на медиафайл.")
        target_user_id = await self._peer_id(chat)
        hook = await self.kernel.hooks.execute(
            "before_message_send",
            {
                "chat_id": chat.id,
                "chat_type": chat.type,
                "sender_id": self.user.id,
                "target_user_id": target_user_id,
                "content": clean_content,
                "message_type": message_type,
                "media_url": media_url,
            },
        )
        if not hook.allowed:
            raise HTTPException(status_code=403, detail=hook.reason or "Отправка запрещена.")

        reply = None
        if reply_to_id is not None:
            reply = await self.session.scalar(
                select(Message).where(
                    Message.id == reply_to_id,
                    Message.chat_id == chat.id,
                    Message.is_deleted_for_all.is_(False),
                )
            )
            if reply is None or self.user.id in (reply.deleted_for_users or []):
                raise HTTPException(status_code=404, detail="Сообщение для ответа не найдено.")

        message = Message(
            chat_id=chat.id,
            sender_id=self.user.id,
            sender_type="user",
            content=clean_content,
            msg_type=message_type,
            media_url=media_url,
            reply_to_id=reply.id if reply else None,
        )
        self.session.add(message)
        chat.updated_at = datetime.now(timezone.utc)
        await self.session.commit()
        await self.session.refresh(message)
        response = await self.serialize_message(message, reply=reply)
        recipients = await self.participant_ids(chat)
        await self._invalidate_chat_lists(recipients)
        event = {"type": "chat.message.new", "message": response.model_dump(mode="json")}
        await self.kernel.ws_manager.send_to_many(recipients, event)
        await self.kernel.event_bus.emit(
            "message.created",
            {
                "chat_id": chat.id,
                "sender_id": self.user.id,
                "target_user_id": target_user_id,
                "sender_type": "user",
                "message": response.model_dump(mode="json"),
            },
        )
        return response

    async def edit_message(self, message_id: int, content: str) -> MessageResponse:
        message = await self._owned_message(message_id)
        if message.sender_id != self.user.id:
            raise HTTPException(status_code=403, detail="Можно редактировать только свои сообщения.")
        if message.msg_type != "text" or message.is_deleted_for_all:
            raise HTTPException(status_code=400, detail="Редактировать можно только текстовые сообщения.")
        clean_content = content.strip()
        if not clean_content:
            raise HTTPException(status_code=422, detail="Сообщение не может быть пустым.")
        message.content = clean_content
        message.is_edited = True
        await self.session.commit()
        await self.session.refresh(message)
        response = await self.serialize_message(message)
        chat = await self.get_chat(message.chat_id)
        recipients = await self.participant_ids(chat)
        await self._invalidate_chat_lists(recipients)
        await self.kernel.ws_manager.send_to_many(
            recipients,
            {"type": "chat.message.edited", "message": response.model_dump(mode="json")},
        )
        return response

    async def delete_message(
        self,
        message_id: int,
        scope: Literal["me", "all"],
    ) -> dict[str, Any]:
        message = await self._owned_message(message_id)
        if scope == "me":
            deleted_for = list(message.deleted_for_users or [])
            if self.user.id not in deleted_for:
                deleted_for.append(self.user.id)
                message.deleted_for_users = deleted_for
                await self.session.commit()
            await self._invalidate_chat_lists((self.user.id,))
            return {"ok": True, "scope": "me", "message_id": message.id}
        if message.sender_id != self.user.id:
            raise HTTPException(
                status_code=403,
                detail="Удалить у всех можно только собственное сообщение.",
            )
        message.is_deleted_for_all = True
        message.content = None
        message.media_url = None
        await self.session.commit()
        chat = await self.get_chat(message.chat_id)
        recipients = await self.participant_ids(chat)
        await self._invalidate_chat_lists(recipients)
        await self.kernel.ws_manager.send_to_many(
            recipients,
            {
                "type": "chat.message.deleted",
                "scope": "all",
                "message_id": message.id,
                "chat_id": message.chat_id,
                "content": DELETED_MESSAGE_TEXT,
            },
        )
        return {"ok": True, "scope": "all", "message_id": message.id}

    async def serialize_message(
        self,
        message: Message,
        reply: Message | None = None,
    ) -> MessageResponse:
        if reply is None and message.reply_to_id is not None:
            reply = await self.session.get(Message, message.reply_to_id)
        reply_summary = None
        if reply is not None:
            reply_summary = ReplySummary(
                id=reply.id,
                sender_id=reply.sender_id,
                sender_type=reply.sender_type,
                content=DELETED_MESSAGE_TEXT if reply.is_deleted_for_all else reply.content,
                is_deleted_for_all=reply.is_deleted_for_all,
            )
        return MessageResponse(
            id=message.id,
            chat_id=message.chat_id,
            sender_id=message.sender_id,
            sender_type=message.sender_type,
            content=DELETED_MESSAGE_TEXT if message.is_deleted_for_all else message.content,
            msg_type=message.msg_type,
            media_url=message.media_url,
            media_meta=message.media_meta,
            reply_to_id=message.reply_to_id,
            reply_to=reply_summary,
            is_edited=message.is_edited,
            is_deleted_for_all=message.is_deleted_for_all,
            created_at=message.created_at,
        )

    async def _owned_message(self, message_id: int) -> Message:
        message = await self.session.get(Message, message_id)
        if message is None:
            raise HTTPException(status_code=404, detail="Сообщение не найдено.")
        await self.get_chat(message.chat_id)
        return message

    async def _peer_id(self, chat: Chat) -> int | None:
        if chat.type == "ai_personal":
            if chat.owner_id != self.user.id:
                raise HTTPException(status_code=404, detail="Чат не найден.")
            return None
        if chat.type != "direct":
            return None
        return await self.session.scalar(
            select(ChatMember.user_id).where(
                ChatMember.chat_id == chat.id,
                ChatMember.user_id != self.user.id,
            ).limit(1)
        )

    async def participant_ids(self, chat: Chat) -> list[int]:
        if chat.type == "ai_personal":
            member_ids = list(
                (
                    await self.session.scalars(
                        select(ChatMember.user_id).where(ChatMember.chat_id == chat.id)
                    )
                ).all()
            )
            if chat.owner_id != self.user.id or member_ids != [self.user.id]:
                return []
            return [self.user.id]
        return list(
            (
                await self.session.scalars(
                    select(ChatMember.user_id).where(ChatMember.chat_id == chat.id)
                )
            ).all()
        )
