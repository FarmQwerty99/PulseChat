from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any, Iterable, Literal

from fastapi import BackgroundTasks, HTTPException
from pydantic import ValidationError
from sqlalchemy import and_, cast, func, literal, not_, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.types import String

from core.context import KernelContext
from core.logger import get_logger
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
MESSAGE_PAGE_CACHE_TTL_SECONDS = 30
MESSAGE_PAGE_CACHE_LIMIT = 50
logger = get_logger(__name__)
_MESSAGE_DELIVERY_TASKS: set[asyncio.Task[None]] = set()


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


async def _finish_message_delivery(
    kernel: KernelContext,
    chat_id: int,
    sender_id: int,
    target_user_id: int | None,
    message_data: dict[str, Any],
) -> None:
    try:
        async with kernel.db_session_factory() as session:
            chat = await session.get(Chat, chat_id)
            if chat is None:
                logger.warning(
                    "Message delivery skipped; chat no longer exists",
                    extra={"chat_id": chat_id},
                )
                return
            chat.updated_at = datetime.now(timezone.utc)
            recipients = list(
                (
                    await session.scalars(
                        select(ChatMember.user_id).where(ChatMember.chat_id == chat_id)
                    )
                ).all()
            )
            await session.commit()

        await kernel.cache.delete_many(
            [
                *(f"chat:list:v1:{user_id}" for user_id in recipients),
                *(
                    f"chat:messages:v1:{chat_id}:{user_id}:first50"
                    for user_id in recipients
                ),
            ]
        )
        await kernel.ws_manager.send_to_many(
            recipients,
            {"type": "chat.message.new", "message": message_data},
        )
        await kernel.event_bus.emit(
            "message.created",
            {
                "chat_id": chat_id,
                "sender_id": sender_id,
                "target_user_id": target_user_id,
                "sender_type": "user",
                "message": message_data,
            },
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.exception(
            "Post-send message delivery failed",
            extra={"chat_id": chat_id, "message_id": message_data.get("id")},
        )
        try:
            await kernel.registry.record_error("chat", str(exc), title="Чаты")
        except Exception:
            logger.exception(
                "Could not report post-send delivery failure",
                extra={"chat_id": chat_id},
            )


def _schedule_message_delivery(
    kernel: KernelContext,
    chat_id: int,
    sender_id: int,
    target_user_id: int | None,
    message_data: dict[str, Any],
) -> None:
    task = asyncio.create_task(
        _finish_message_delivery(
            kernel,
            chat_id,
            sender_id,
            target_user_id,
            message_data,
        ),
        name=f"chat-message-delivery-{message_data.get('id')}",
    )
    _MESSAGE_DELIVERY_TASKS.add(task)
    task.add_done_callback(_MESSAGE_DELIVERY_TASKS.discard)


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
        await self.kernel.cache.delete_many(
            [self._chat_list_cache_key(user_id) for user_id in set(user_ids)]
        )

    @staticmethod
    def _message_page_cache_key(chat_id: int, user_id: int) -> str:
        return f"chat:messages:v1:{chat_id}:{user_id}:first50"

    async def _invalidate_chat_data(
        self,
        chat_id: int,
        user_ids: Iterable[int],
    ) -> None:
        participants = set(user_ids)
        await self.kernel.cache.delete_many(
            [
                *(
                    self._chat_list_cache_key(user_id)
                    for user_id in participants
                ),
                *(
                    self._message_page_cache_key(chat_id, user_id)
                    for user_id in participants
                ),
            ]
        )

    def _not_deleted_for_user(self):
        dialect = self.session.get_bind().dialect.name
        if dialect == "sqlite":
            deleted_users = func.json_each(Message.deleted_for_users).table_valued(
                "value"
            ).alias("deleted_user")
        elif dialect == "postgresql":
            deleted_users = func.json_array_elements_text(
                Message.deleted_for_users
            ).table_valued("value").alias("deleted_user")
        else:
            return true()
        return not_(
            select(literal(1))
            .select_from(deleted_users)
            .where(cast(deleted_users.c.value, String) == str(self.user.id))
            .exists()
        )

    async def _authorized_chat_context(
        self,
        chat_id: int,
        *,
        include_peer: bool = False,
    ) -> tuple[Chat, int | None]:
        membership = aliased(ChatMember)
        member_count = (
            select(func.count(ChatMember.id))
            .where(ChatMember.chat_id == Chat.id)
            .correlate(Chat)
            .scalar_subquery()
        )
        statement = select(Chat, membership.id, member_count).outerjoin(
            membership,
            and_(
                membership.chat_id == Chat.id,
                membership.user_id == self.user.id,
            ),
        )
        if include_peer:
            peer_membership = aliased(ChatMember)
            statement = statement.add_columns(peer_membership.user_id).outerjoin(
                peer_membership,
                and_(
                    peer_membership.chat_id == Chat.id,
                    peer_membership.user_id != self.user.id,
                    Chat.type == "direct",
                ),
            )
        statement = statement.where(Chat.id == chat_id)
        if include_peer:
            statement = statement.limit(1)
        row = (await self.session.execute(statement)).one_or_none()
        if row is None:
            raise HTTPException(status_code=404, detail="Чат не найден.")
        chat, member_id, member_total = row[0], row[1], row[2]
        if chat.type == "ai_personal":
            if (
                chat.owner_id != self.user.id
                or member_id is None
                or member_total != 1
            ):
                raise HTTPException(status_code=404, detail="Чат не найден.")
        elif member_id is None:
            raise HTTPException(status_code=403, detail="Нет доступа к этому чату.")
        peer_id = row[3] if include_peer else None
        return chat, peer_id

    async def get_chat(self, chat_id: int) -> Chat:
        chat, _ = await self._authorized_chat_context(chat_id)
        return chat

    async def list_chats(self) -> list[ChatListItem]:
        cache_key = self._chat_list_cache_key(self.user.id)
        cached = await self.kernel.cache.get(cache_key)
        if isinstance(cached, list):
            try:
                return [ChatListItem.model_validate(item) for item in cached]
            except ValidationError:
                await self.kernel.cache.delete(cache_key)

        await self.kernel.event_bus.emit(
            "ai.ensure_chat",
            {"user_id": self.user.id},
        )
        peer_membership = aliased(ChatMember)
        rows = (
            await self.session.execute(
                select(Chat, User)
                .join(ChatMember, ChatMember.chat_id == Chat.id)
                .outerjoin(
                    peer_membership,
                    and_(
                        peer_membership.chat_id == Chat.id,
                        peer_membership.user_id != self.user.id,
                        Chat.type == "direct",
                    ),
                )
                .outerjoin(User, User.id == peer_membership.user_id)
                .where(ChatMember.user_id == self.user.id)
            )
        ).all()
        chats_by_id = {chat.id: chat for chat, _ in rows}
        users_by_id = {
            chat.id: peer
            for chat, peer in rows
            if chat.type == "direct" and peer is not None
        }
        chats = list(chats_by_id.values())
        chat_ids = list(chats_by_id)
        if not chat_ids:
            return await self._cache_chat_list([])
        chats = [
            chat
            for chat in chats
            if chat.type != "ai_personal" or chat.owner_id == self.user.id
        ]
        chat_ids = [chat.id for chat in chats]
        if not chat_ids:
            return await self._cache_chat_list([])
        ranked_messages = (
            select(
                Message,
                func.row_number()
                .over(
                    partition_by=Message.chat_id,
                    order_by=(Message.created_at.desc(), Message.id.desc()),
                )
                .label("message_rank"),
            )
            .where(
                Message.chat_id.in_(chat_ids),
                Message.is_deleted_for_all.is_(False),
                self._not_deleted_for_user(),
            )
            .subquery()
        )
        latest_message = aliased(Message, ranked_messages)
        latest_messages = list(
            (
                await self.session.scalars(
                    select(latest_message).where(ranked_messages.c.message_rank == 1)
                )
            ).all()
        )
        serialized_latest = await self.serialize_messages(latest_messages)
        latest_response_by_chat = {
            message.chat_id: response
            for message, response in zip(latest_messages, serialized_latest)
        }
        peer_ids = list(
            dict.fromkeys(
                peer.id
                for chat in chats
                if chat.type == "direct"
                for peer in (users_by_id.get(chat.id),)
                if peer is not None
            )
        )
        online_values = await self.kernel.cache.exists_many(
            [f"online:user:{peer_id}" for peer_id in peer_ids]
        )
        online_by_user_id = dict(zip(peer_ids, online_values))

        items: list[ChatListItem] = []
        for chat in chats:
            peer: User | None = None
            online = False
            if chat.type == "direct":
                peer = users_by_id.get(chat.id)
                if peer is not None:
                    online = online_by_user_id.get(peer.id, False)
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
                    latest_message=latest_response_by_chat.get(chat.id),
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
        cache_key = self._message_page_cache_key(chat_id, self.user.id)
        cache_first_page = before_id is None and limit == MESSAGE_PAGE_CACHE_LIMIT
        if cache_first_page:
            cached = await self.kernel.cache.get(cache_key)
            if isinstance(cached, dict):
                try:
                    return MessagePage.model_validate(cached)
                except ValidationError:
                    await self.kernel.cache.delete(cache_key)

        statement = select(Message).where(Message.chat_id == chat_id)
        statement = statement.where(self._not_deleted_for_user())
        if before_id is not None:
            statement = statement.where(Message.id < before_id)
        selected = list(
            (
                await self.session.scalars(
                    statement.order_by(Message.id.desc()).limit(limit + 1)
                )
            ).all()
        )
        has_more = len(selected) > limit
        selected = selected[:limit]
        selected.reverse()
        response = MessagePage(
            messages=await self.serialize_messages(selected),
            has_more=has_more,
        )
        if cache_first_page:
            await self.kernel.cache.set(
                cache_key,
                response.model_dump(mode="json"),
                ttl=MESSAGE_PAGE_CACHE_TTL_SECONDS,
            )
        return response

    async def send_message(
        self,
        chat_id: int,
        content: str,
        message_type: Literal["text", "image", "video", "voice", "sticker"] = "text",
        media_url: str | None = None,
        media_meta: dict[str, Any] | None = None,
        reply_to_id: int | None = None,
        background_tasks: BackgroundTasks | None = None,
    ) -> MessageResponse:
        chat, target_user_id = await self._authorized_chat_context(
            chat_id,
            include_peer=True,
        )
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
        clean_media_meta = None
        if message_type == "voice" and media_meta is not None:
            duration = media_meta.get("duration_seconds")
            if (
                isinstance(duration, bool)
                or not isinstance(duration, (int, float))
                or not 0 < duration <= 86_400
            ):
                raise HTTPException(
                    status_code=422,
                    detail="Недопустимая длительность голосового сообщения.",
                )
            clean_media_meta = {"duration_seconds": round(float(duration), 3)}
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
            media_meta=clean_media_meta,
            reply_to_id=reply.id if reply else None,
        )
        self.session.add(message)
        await self.session.commit()
        response = await self.serialize_message(message, reply=reply)
        message_data = response.model_dump(mode="json")
        if background_tasks is not None:
            background_tasks.add_task(
                _finish_message_delivery,
                self.kernel,
                chat.id,
                self.user.id,
                target_user_id,
                message_data,
            )
        else:
            _schedule_message_delivery(
                self.kernel,
                chat.id,
                self.user.id,
                target_user_id,
                message_data,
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
        await self._invalidate_chat_data(chat.id, recipients)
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
            changed = self.user.id not in deleted_for
            if changed:
                deleted_for.append(self.user.id)
                message.deleted_for_users = deleted_for
                await self.session.commit()
            await self._invalidate_chat_data(message.chat_id, (self.user.id,))
            if changed:
                await self.kernel.ws_manager.send_to_many(
                    [self.user.id],
                    {
                        "type": "chat.message.deleted",
                        "scope": "me",
                        "message_id": message.id,
                        "chat_id": message.chat_id,
                    },
                )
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
        await self._invalidate_chat_data(chat.id, recipients)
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
        return self._message_response(message, reply)

    async def serialize_messages(
        self,
        messages: list[Message],
    ) -> list[MessageResponse]:
        reply_ids = {
            message.reply_to_id
            for message in messages
            if message.reply_to_id is not None
        }
        replies_by_id = (
            {
                reply.id: reply
                for reply in (
                    await self.session.scalars(
                        select(Message).where(Message.id.in_(reply_ids))
                    )
                ).all()
            }
            if reply_ids
            else {}
        )
        return [
            self._message_response(
                message,
                replies_by_id.get(message.reply_to_id),
            )
            for message in messages
        ]

    @staticmethod
    def _message_response(
        message: Message,
        reply: Message | None,
    ) -> MessageResponse:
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
