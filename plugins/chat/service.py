from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import re
from typing import Any, Iterable, Literal

from fastapi import BackgroundTasks, HTTPException
from pydantic import ValidationError
from sqlalchemy import and_, cast, delete, func, literal, not_, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.types import String

from core.context import KernelContext
from core.logger import get_logger
from models import Chat, ChatMember, Friendship, Message, User, UserBlock
from plugins.chat.schemas import (
    ChatListItem,
    GroupMemberItem,
    MessagePage,
    MessageResponse,
    ReplySummary,
    UserSummary,
    validate_group_avatar_url,ChatMediaItem, ChatMediaPage, CommonGroupItem, GroupInfoResponse, UserProfileResponse
    
)

from plugins.economy.service import EconomyService
DELETED_MESSAGE_TEXT = "Это сообщение удалено."
CHAT_LIST_CACHE_TTL_SECONDS = 20
MESSAGE_PAGE_CACHE_TTL_SECONDS = 30
MESSAGE_PAGE_CACHE_LIMIT = 50
logger = get_logger(__name__)
_MESSAGE_DELIVERY_TASKS: set[asyncio.Task[None]] = set()
URL_PATTERN = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)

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
                        select(ChatMember.user_id).where(
                            ChatMember.chat_id == chat_id,
                            ChatMember.is_active.is_(True),
                        )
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
        require_active: bool = True,
    ) -> tuple[Chat, int | None]:
        membership = aliased(ChatMember)
        member_count = (
            select(func.count(ChatMember.id))
            .where(ChatMember.chat_id == Chat.id, ChatMember.is_active.is_(True))
            .correlate(Chat)
            .scalar_subquery()
        )
        statement = select(Chat, membership, member_count).outerjoin(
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
        chat, member, member_total = row[0], row[1], row[2]
        if chat.type == "ai_personal":
            if (
                chat.owner_id != self.user.id
                or member is None
                or not member.is_active
                or member_total != 1
            ):
                raise HTTPException(status_code=404, detail="Чат не найден.")
        elif member is None:
            raise HTTPException(status_code=403, detail="Нет доступа к этому чату.")
        elif require_active and not member.is_active:
            raise HTTPException(status_code=403, detail="Вы больше не являетесь участником этого чата.")
        peer_id = row[3] if include_peer else None
        return chat, peer_id

    async def get_chat(self, chat_id: int, *, require_active: bool = True) -> Chat:
        chat, _ = await self._authorized_chat_context(chat_id, require_active=require_active)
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
                select(Chat, User, ChatMember)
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
        chats_by_id = {chat.id: chat for chat, _, _ in rows}
        memberships_by_chat = {chat.id: membership for chat, _, membership in rows}
        users_by_id = {
            chat.id: peer
            for chat, peer, _ in rows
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
        user_membership = aliased(ChatMember)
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
            .join(
                user_membership,
                and_(
                    user_membership.chat_id == Message.chat_id,
                    user_membership.user_id == self.user.id,
                ),
            )
            .where(
                Message.chat_id.in_(chat_ids),
                Message.is_deleted_for_all.is_(False),
                self._not_deleted_for_user(),
                or_(
                    user_membership.is_active.is_(True),
                    user_membership.left_at.is_(None),
                    Message.created_at <= user_membership.left_at,
                ),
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
        cosmetics_by_user_id = await EconomyService(self.session).get_equipped_map_bulk(peer_ids)
        group_ids = [chat.id for chat in chats if chat.type == "group"]
        member_counts: dict[int, int] = {}
        if group_ids:
            count_rows = (
                await self.session.execute(
                    select(ChatMember.chat_id, func.count(ChatMember.id))
                    .where(
                        ChatMember.chat_id.in_(group_ids),
                        ChatMember.is_active.is_(True),
                    )
                    .group_by(ChatMember.chat_id)
                )
            ).all()
            member_counts = {chat_id: int(total) for chat_id, total in count_rows}

        items: list[ChatListItem] = []
        for chat in chats:
            peer: User | None = None
            online = False
            online_status_str: str | None = None
            if chat.type == "direct":
                peer = users_by_id.get(chat.id)
                if peer is not None:
                    online = online_by_user_id.get(peer.id, False)
                    online_status_str = online_status(peer, online)
            elif chat.type == "ai_personal":
                # ИИ-бот всегда онлайн
                online = True
                online_status_str = "в сети"
            membership = memberships_by_chat.get(chat.id)
            items.append(
                ChatListItem(
                    id=chat.id,
                    type=chat.type,
                    title=chat.title,
                    description=chat.description,
                    avatar_url=chat.avatar_url,
                    owner_id=chat.owner_id,
                    is_member=bool(membership.is_active) if membership is not None else False,
                    peer=(
                        UserSummary(
                            id=peer.id,
                            display_name=peer.display_name,
                            username=peer.username,
                            avatar_url=peer.avatar_url,
                            equipped_cosmetics=cosmetics_by_user_id.get(peer.id, {}),
                        )
                        if peer is not None
                        else None
                    ),
                    member_count=member_counts.get(chat.id) if chat.type == "group" else None,
                    online=online,
                    online_status=online_status_str,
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
        target_cosmetics = await EconomyService(self.session).get_equipped_map(target.id)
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
                equipped_cosmetics=target_cosmetics,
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
        await self.get_chat(chat_id, require_active=False)
        membership = await self._get_group_member(chat_id, self.user.id, active_only=False)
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
        if membership is not None and not membership.is_active and membership.left_at is not None:
            statement = statement.where(Message.created_at <= membership.left_at)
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
        message = await self._owned_message(message_id, require_active=(scope != "me"))
        chat = await self.get_chat(message.chat_id, require_active=(scope != "me"))
        if scope == "me":
            if message.chat_id:
                membership = await self._get_group_member(message.chat_id, self.user.id, active_only=False)
                if (
                    membership is not None
                    and not membership.is_active
                    and membership.left_at is not None
                    and _utc_datetime(message.created_at) > _utc_datetime(membership.left_at)
                ):
                    raise HTTPException(status_code=403, detail="Нет доступа к этому сообщению.")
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

        await self._ensure_can_delete_for_all(chat, message)
        message.is_deleted_for_all = True
        message.content = None
        message.media_url = None
        await self.session.commit()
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
    #функция которая сериализует сообщение в формат MessageResponse, включая информацию о сообщении, на которое оно отвечает (если есть).
    
    async def serialize_message(
        self,
        message: Message,
        reply: Message | None = None,
    ) -> MessageResponse:
        if reply is None and message.reply_to_id is not None:
            reply = await self.session.get(Message, message.reply_to_id)
        sender_user = (
            await self.session.get(User, message.sender_id)
            if message.sender_id is not None
            else None
        )
        sender_cosmetics = (
            await EconomyService(self.session).get_equipped_map(sender_user.id)
            if sender_user is not None
            else {}
        )
        return self._message_response(message, reply, sender_user, sender_cosmetics)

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
        sender_ids = {
            message.sender_id
            for message in messages
            if message.sender_id is not None
        }
        senders_by_id = (
            {
                user.id: user
                for user in (
                    await self.session.scalars(
                        select(User).where(User.id.in_(sender_ids))
                    )
                ).all()
            }
            if sender_ids
            else {}
        )
        cosmetics_by_sender = await EconomyService(self.session).get_equipped_map_bulk(sender_ids)
        return [
            self._message_response(
                message,
                replies_by_id.get(message.reply_to_id),
                senders_by_id.get(message.sender_id) if message.sender_id else None,
                cosmetics_by_sender.get(message.sender_id, {}) if message.sender_id else {},
            )
            for message in messages
        ]

    @staticmethod
    def _message_response(
        message: Message,
        reply: Message | None,
        sender: User | None = None,
        sender_cosmetics: dict[str, dict[str, Any]] | None = None,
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
        sender_summary = (
            UserSummary(
                id=sender.id,
                display_name=sender.display_name,
                username=sender.username,
                avatar_url=sender.avatar_url,
                equipped_cosmetics=sender_cosmetics or {},
            )
            if sender is not None
            else None
        )
        return MessageResponse(
            id=message.id,
            chat_id=message.chat_id,
            sender_id=message.sender_id,
            sender_type=message.sender_type,
            sender=sender_summary,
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
    async def _get_group_member(
        self,
        chat_id: int,
        user_id: int,
        *,
        active_only: bool = True,
    ) -> ChatMember | None:
        statement = select(ChatMember).where(
            ChatMember.chat_id == chat_id,
            ChatMember.user_id == user_id,
        )
        if active_only:
            statement = statement.where(ChatMember.is_active.is_(True))
        return await self.session.scalar(statement)

    async def _ensure_can_delete_for_all(self, chat: Chat, message: Message) -> None:
        if chat.type != "group":
            if message.sender_id != self.user.id:
                raise HTTPException(
                    status_code=403,
                    detail="Удалить у всех можно только собственное сообщение.",
                )
            return

        actor = await self._get_group_member(chat.id, self.user.id, active_only=True)
        if actor is None:
            raise HTTPException(status_code=403, detail="Недостаточно прав для удаления сообщения.")
        if actor.role == "owner":
            return
        if actor.role == "admin":
            if message.sender_id == self.user.id:
                return
            sender_member = (
                await self._get_group_member(chat.id, message.sender_id, active_only=True)
                if message.sender_id is not None
                else None
            )
            is_owner_message = message.sender_id is not None and (
                message.sender_id == chat.owner_id
                or (sender_member is not None and sender_member.role == "owner")
            )
            if is_owner_message:
                raise HTTPException(
                    status_code=403,
                    detail="Администратор не может удалять сообщения владельца группы.",
                )
            return
        if message.sender_id != self.user.id:
            raise HTTPException(
                status_code=403,
                detail="Удалить у всех можно только собственное сообщение.",
            )

    async def _owned_message(
        self,
        message_id: int,
        *,
        require_active: bool = True,
    ) -> Message:
        message = await self.session.get(Message, message_id)
        if message is None:
            raise HTTPException(status_code=404, detail="Сообщение не найдено.")
        await self.get_chat(message.chat_id, require_active=require_active)
        return message

    async def participant_ids(self, chat: Chat) -> list[int]:
        if chat.type == "ai_personal":
            member_ids = list(
                (
                    await self.session.scalars(
                        select(ChatMember.user_id).where(
                            ChatMember.chat_id == chat.id,
                            ChatMember.is_active.is_(True),
                        )
                    )
                ).all()
            )
            if chat.owner_id != self.user.id or member_ids != [self.user.id]:
                return []
            return [self.user.id]
        return list(
            (
                await self.session.scalars(
                    select(ChatMember.user_id).where(
                        ChatMember.chat_id == chat.id,
                        ChatMember.is_active.is_(True),
                    )
                )
            ).all()
        )
    async def _post_system_message(
        self,
        chat_id: int,
        text_content: str,
        *,
        created_at: datetime | None = None,
    ) -> None:
        sys_msg = Message(
            chat_id=chat_id,
            sender_id=self.user.id,
            sender_type="system",
            content=text_content,
            msg_type="text",
            **(
                {"created_at": created_at}
                if created_at is not None
                else {}
            ),
        )
        self.session.add(sys_msg)
        await self.session.flush()
        serialized = await self.serialize_message(sys_msg)
        recipients = list(
            (
                await self.session.scalars(
                    select(ChatMember.user_id).where(
                        ChatMember.chat_id == chat_id,
                        ChatMember.is_active.is_(True),
                    )
                )
            ).all()
        )
        await self._invalidate_chat_data(chat_id, recipients)
        await self.kernel.ws_manager.send_to_many(
            recipients,
            {"type": "chat.message.new", "message": serialized.model_dump(mode="json")},
        )

    async def _validate_group_invitees(self, candidate_ids: Iterable[int]) -> list[User]:
        unique_ids = [uid for uid in dict.fromkeys(candidate_ids) if uid != self.user.id]
        if not unique_ids:
            return []
        users = list(
            (
                await self.session.scalars(
                    select(User).where(User.id.in_(unique_ids), User.is_banned.is_(False))
                )
            ).all()
        )
        if len(users) != len(unique_ids):
            raise HTTPException(
                status_code=404,
                detail="Один или несколько пользователей не найдены или заблокированы.",
            )

        blocked_row = await self.session.scalar(
            select(UserBlock.id)
            .where(
                or_(
                    and_(
                        UserBlock.blocker_id == self.user.id,
                        UserBlock.blocked_id.in_(unique_ids),
                    ),
                    and_(
                        UserBlock.blocker_id.in_(unique_ids),
                        UserBlock.blocked_id == self.user.id,
                    ),
                )
            )
            .limit(1)
        )
        if blocked_row is not None:
            raise HTTPException(
                status_code=403,
                detail="Нельзя добавить пользователя из-за настроек чёрного списка.",
            )
        return users

    async def create_group(
        self,
        title: str,
        member_ids: list[int],
        description: str | None = None,
    ) -> ChatListItem:
        clean_title = title.strip()
        if not clean_title:
            raise HTTPException(status_code=422, detail="Введите название группы.")
        clean_desc = description.strip() if description and description.strip() else None

        invitees = await self._validate_group_invitees(member_ids)
        if not invitees:
            raise HTTPException(
                status_code=422,
                detail="Добавьте хотя бы 1 участника (минимум 2 человека в группе).",
            )

        group = Chat(
            type="group",
            title=clean_title,
            description=clean_desc,
            owner_id=self.user.id,
        )
        self.session.add(group)
        await self.session.flush()

        members = [
            ChatMember(chat_id=group.id, user_id=self.user.id, role="owner"),
            *(
                ChatMember(chat_id=group.id, user_id=invitee.id, role="member")
                for invitee in invitees
            ),
        ]
        self.session.add_all(members)
        await self.session.commit()
        await self.session.refresh(group)

        all_user_ids = [self.user.id, *(u.id for u in invitees)]
        await self._invalidate_chat_lists(all_user_ids)
        chat_item = ChatListItem(
            id=group.id,
            type="group",
            title=group.title,
            description=group.description,
            avatar_url=group.avatar_url,
            owner_id=group.owner_id,
            member_count=len(all_user_ids),
            updated_at=group.updated_at,
        )
        await self.kernel.ws_manager.send_to_many(
            [u.id for u in invitees],
            {"type": "chat.group.created", "chat": chat_item.model_dump(mode="json")},
        )
        await self._post_system_message(
            group.id,
            f"{self.user.display_name} создал(а) группу «{group.title}»",
        )
        await self.session.commit()
        return chat_item

    async def update_group(
        self,
        chat_id: int,
        title: str | None = None,
        description: str | None = None,
        avatar_url: str | None = None,
    ) -> ChatListItem:
        chat = await self.get_chat(chat_id)
        if chat.type != "group":
            raise HTTPException(status_code=400, detail="Изменять можно только группы.")
        actor = await self._get_group_member(chat_id, self.user.id)
        if actor is None or actor.role not in ("owner", "admin"):
            raise HTTPException(status_code=403, detail="Недостаточно прав для изменения группы.")
        if title is not None:
            clean_title = title.strip()
            if not clean_title:
                raise HTTPException(status_code=422, detail="Название не может быть пустым.")
            chat.title = clean_title
        if description is not None:
            chat.description = description.strip() or None
        if avatar_url is not None:
            try:
                chat.avatar_url = validate_group_avatar_url(avatar_url)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        await self.session.commit()
        await self.session.refresh(chat)

        recipients = await self.participant_ids(chat)
        await self._invalidate_chat_lists(recipients)
        item = ChatListItem(
            id=chat.id,
            type="group",
            title=chat.title,
            description=chat.description,
            avatar_url=chat.avatar_url,
            owner_id=chat.owner_id,
            member_count=len(recipients),
            updated_at=chat.updated_at,
        )
        await self.kernel.ws_manager.send_to_many(
            recipients,
            {"type": "chat.group.updated", "chat": item.model_dump(mode="json")},
        )
        return item

    async def list_group_members(self, chat_id: int) -> list[GroupMemberItem]:
        chat = await self.get_chat(chat_id, require_active=False)
        if chat.type != "group":
            raise HTTPException(status_code=400, detail="Список участников доступен только для групп.")
        viewer_membership = await self._get_group_member(chat_id, self.user.id, active_only=False)
        stmt = (
            select(ChatMember, User)
            .join(User, User.id == ChatMember.user_id)
            .where(ChatMember.chat_id == chat_id)
        )
        if viewer_membership is not None and not viewer_membership.is_active and viewer_membership.left_at is not None:
            stmt = stmt.where(
                ChatMember.joined_at <= viewer_membership.left_at,
                or_(
                    ChatMember.is_active.is_(True),
                    ChatMember.left_at >= viewer_membership.left_at,
                ),
            )
        else:
            stmt = stmt.where(ChatMember.is_active.is_(True))

        rows = (await self.session.execute(stmt.order_by(ChatMember.joined_at.asc()))).all()
        online_flags = await self.kernel.cache.exists_many(
            [f"online:user:{user.id}" for _, user in rows]
        )
        cosmetics_by_user = await EconomyService(self.session).get_equipped_map_bulk(
            [user.id for _, user in rows]
        )
        return [
            GroupMemberItem(
                user=UserSummary(
                    id=user.id,
                    display_name=user.display_name,
                    username=user.username,
                    avatar_url=user.avatar_url,
                    equipped_cosmetics=cosmetics_by_user.get(user.id, {}),
                ),
                role=member.role,  # type: ignore[arg-type]
                online=is_online if (viewer_membership and viewer_membership.is_active) else False,
                joined_at=member.joined_at,
            )
            for (member, user), is_online in zip(rows, online_flags)
        ]

    async def add_group_members(self, chat_id: int, user_ids: list[int]) -> list[GroupMemberItem]:
        chat = await self.get_chat(chat_id)
        if chat.type != "group":
            raise HTTPException(status_code=400, detail="Добавлять участников можно только в группы.")
        actor = await self._get_group_member(chat_id, self.user.id, active_only=True)
        if actor is None or actor.role not in ("owner", "admin"):
            raise HTTPException(status_code=403, detail="Только владелец или админ может добавлять участников.")

        invitees = await self._validate_group_invitees(user_ids)
        existing_members = {
            member.user_id: member
            for member in (
                await self.session.scalars(
                    select(ChatMember).where(
                        ChatMember.chat_id == chat_id,
                        ChatMember.user_id.in_([u.id for u in invitees]),
                    )
                )
            ).all()
        }
        added_users: list[User] = []
        for user in invitees:
            existing = existing_members.get(user.id)
            if existing is not None:
                if existing.is_active:
                    continue
                existing.is_active = True
                existing.role = "member"
                existing.left_at = None
                existing.joined_at = datetime.now(timezone.utc)
                added_users.append(user)
            else:
                self.session.add(
                    ChatMember(chat_id=chat_id, user_id=user.id, role="member", is_active=True)
                )
                added_users.append(user)

        if not added_users:
            return await self.list_group_members(chat_id)

        await self.session.flush()
        added_names = ", ".join(u.display_name for u in added_users)
        await self._post_system_message(
            chat_id,
            f"{self.user.display_name} добавил(а) {added_names}",
        )
        await self.session.commit()

        all_recipients = await self.participant_ids(chat)
        await self._invalidate_chat_data(chat_id, all_recipients)
        await self.kernel.ws_manager.send_to_many(
            all_recipients,
            {"type": "chat.group.updated", "chat_id": chat_id},
        )
        return await self.list_group_members(chat_id)

    async def remove_group_member(self, chat_id: int, target_user_id: int) -> dict[str, Any]:
        chat = await self.get_chat(chat_id)
        if chat.type != "group":
            raise HTTPException(status_code=400, detail="Операция доступна только для групп.")
        actor = await self._get_group_member(chat_id, self.user.id, active_only=True)
        target = await self._get_group_member(chat_id, target_user_id, active_only=True)
        if actor is None:
            raise HTTPException(status_code=403, detail="Вы больше не являетесь участником этого чата.")
        if target is None:
            raise HTTPException(status_code=404, detail="Участник не найден.")

        is_self_leave = target_user_id == self.user.id
        if not is_self_leave:
            if actor.role not in ("owner", "admin"):
                raise HTTPException(status_code=403, detail="Недостаточно прав для исключения участника.")
            if target.role == "owner":
                raise HTTPException(status_code=403, detail="Нельзя исключить владельца группы.")

        target_user = await self.session.get(User, target_user_id)
        recipients = await self.participant_ids(chat)
        await self.kernel.ws_manager.send_to_many(
            recipients,
            {
                "type": "chat.group.member_removed",
                "chat_id": chat_id,
                "user_id": target_user_id,
            },
        )
        await self._invalidate_chat_data(chat_id, recipients)

        left_at = datetime.now(timezone.utc)
        was_owner = target.role == "owner"
        target.is_active = False
        target.role = "member"
        target.left_at = left_at
        await self.session.flush()

        # Если владелец вышел — передаём права следующему активному участнику.
        remaining_member = await self.session.scalar(
            select(ChatMember)
            .where(
                ChatMember.chat_id == chat_id,
                ChatMember.is_active.is_(True),
            )
            .order_by(ChatMember.joined_at.asc())
            .limit(1)
        )
        if remaining_member is None:
            chat.owner_id = None
        else:
            if was_owner:
                remaining_member.role = "owner"
                chat.owner_id = remaining_member.user_id
            target_label = target_user.display_name if target_user else f"ID {target_user_id}"
            sys_text = (
                f"{target_label} покинул(а) группу"
                if is_self_leave
                else f"{self.user.display_name} исключил(а) {target_label}"
            )
            await self._post_system_message(
                chat_id,
                sys_text,
                created_at=left_at + timedelta(microseconds=1),
            )

        await self.session.commit()
        return {"ok": True, "chat_id": chat_id, "user_id": target_user_id}

    async def change_group_member_role(
        self,
        chat_id: int,
        target_user_id: int,
        role: Literal["admin", "member"],
    ) -> list[GroupMemberItem]:
        chat = await self.get_chat(chat_id)
        if chat.type != "group":
            raise HTTPException(status_code=400, detail="Роли доступны только в группах.")
        actor = await self._get_group_member(chat_id, self.user.id)
        if actor is None or actor.role not in ("owner", "admin"):
            raise HTTPException(status_code=403, detail="Недостаточно прав для изменения ролей.")
        target = await self._get_group_member(chat_id, target_user_id)
        if target is None:
            raise HTTPException(status_code=404, detail="Участник не найден.")
        if target.role == "owner":
            raise HTTPException(status_code=403, detail="Нельзя изменить роль владельца группы.")
        if target_user_id == self.user.id:
            raise HTTPException(status_code=403, detail="Нельзя изменить собственную роль.")

        target.role = role
        target_user = await self.session.get(User, target_user_id)
        target_label = target_user.display_name if target_user else f"ID {target_user_id}"
        role_label = "администратором" if role == "admin" else "участником"
        await self._post_system_message(
            chat_id,
            f"{self.user.display_name} назначил(а) {target_label} {role_label}",
        )
        await self.session.commit()

        recipients = await self.participant_ids(chat)
        await self.kernel.ws_manager.send_to_many(
            recipients,
            {"type": "chat.group.updated", "chat_id": chat_id},
        )
        return await self.list_group_members(chat_id)

    @staticmethod
    def _extract_links(text: str | None) -> list[str]:
        if not text:
            return []
        return list(dict.fromkeys(URL_PATTERN.findall(text)))

    def _chat_media_items(
        self,
        raw_messages: list[Message],
        senders_by_id: dict[int, User],
    ) -> list[ChatMediaItem]:
        items: list[ChatMediaItem] = []
        for msg in raw_messages:
            links = self._extract_links(msg.content) if msg.msg_type == "text" else []
            if msg.msg_type == "text" and not links:
                continue
            sender = senders_by_id.get(msg.sender_id) if msg.sender_id else None
            items.append(
                ChatMediaItem(
                    id=msg.id,
                    msg_type=msg.msg_type,
                    media_url=msg.media_url,
                    media_meta=msg.media_meta,
                    content=msg.content,
                    links=links,
                    sender_name=sender.display_name if sender else None,
                    created_at=msg.created_at,
                )
            )
        return items

    async def get_chat_media(
        self,
        chat_id: int,
        tab: Literal["media", "links", "audio"] = "media",
        before_id: int | None = None,
        limit: int = 30,
    ) -> ChatMediaPage:
        await self.get_chat(chat_id, require_active=False)
        membership = await self._get_group_member(chat_id, self.user.id, active_only=False)

        stmt = select(Message).where(
            Message.chat_id == chat_id,
            Message.is_deleted_for_all.is_(False),
            self._not_deleted_for_user(),
        )
        if membership is not None and not membership.is_active and membership.left_at is not None:
            stmt = stmt.where(Message.created_at <= membership.left_at)
        if before_id is not None:
            stmt = stmt.where(Message.id < before_id)

        if tab == "media":
            stmt = stmt.where(Message.msg_type.in_(["image", "video"]))
        elif tab == "audio":
            stmt = stmt.where(Message.msg_type == "voice")
        else:
            stmt = stmt.where(
                Message.msg_type == "text",
                or_(
                    Message.content.ilike("%http://%"),
                    Message.content.ilike("%https://%"),
                ),
            )

        rows = list(
            (await self.session.scalars(stmt.order_by(Message.id.desc()).limit(limit + 1))).all()
        )
        has_more = len(rows) > limit
        rows = rows[:limit]

        sender_ids = {m.sender_id for m in rows if m.sender_id is not None}
        senders = (
            {
                u.id: u
                for u in (
                    await self.session.scalars(select(User).where(User.id.in_(sender_ids)))
                ).all()
            }
            if sender_ids
            else {}
        )
        return ChatMediaPage(
            items=self._chat_media_items(rows, senders),
            has_more=has_more,
        )

    async def clear_chat_for_me(self, chat_id: int) -> dict[str, Any]:
        chat = await self.get_chat(chat_id, require_active=False)
        if chat.type == "ai_personal":
            raise HTTPException(status_code=400, detail="Для очистки ИИ-чата используйте специальную кнопку.")

        rows = list(
            (
                await self.session.scalars(
                    select(Message).where(
                        Message.chat_id == chat_id,
                        Message.is_deleted_for_all.is_(False),
                        self._not_deleted_for_user(),
                    )
                )
            ).all()
        )
        from sqlalchemy.orm.attributes import flag_modified

        for msg in rows:
            deleted_for = list(msg.deleted_for_users or [])
            if self.user.id not in deleted_for:
                deleted_for.append(self.user.id)
                msg.deleted_for_users = deleted_for
                flag_modified(msg, "deleted_for_users")

        await self.session.commit()
        await self._invalidate_chat_data(chat_id, (self.user.id,))
        await self.kernel.ws_manager.send_to_many(
            [self.user.id],
            {"type": "chat.cleared", "chat_id": chat_id},
        )
        return {"ok": True, "chat_id": chat_id}

    async def get_user_profile(self, target_user_id: int) -> UserProfileResponse:
        target = await self.session.get(User, target_user_id)
        if target is None:
            raise HTTPException(status_code=404, detail="Пользователь не найден.")

        online = await self.kernel.cache.exists(f"online:user:{target.id}")
        status_text = online_status(target, online)

        target_cosmetics = await EconomyService(self.session).get_equipped_map(target.id)

        if target.id == self.user.id:
            return UserProfileResponse(
                id=target.id,
                public_id=target.public_id,
                username=target.username,
                display_name=target.display_name,
                avatar_url=target.avatar_url,
                bio=target.bio,
                online=True,
                online_status="в сети",
                relationship="self",
                equipped_cosmetics=target_cosmetics,
                
            )

        # Проверка блокировки
        blocks = list(
            (
                await self.session.scalars(
                    select(UserBlock).where(
                        or_(
                            and_(
                                UserBlock.blocker_id == self.user.id,
                                UserBlock.blocked_id == target.id,
                            ),
                            and_(
                                UserBlock.blocker_id == target.id,
                                UserBlock.blocked_id == self.user.id,
                            ),
                        )
                    )
                )
            ).all()
        )
        relationship: Literal[
            "self",
            "friends",
            "none",
            "outgoing_request",
            "incoming_request",
            "blocked_by_me",
            "blocked_me",
        ] = "none"
        friend_request_id: int | None = None

        if any(b.blocker_id == self.user.id for b in blocks):
            relationship = "blocked_by_me"
        elif any(b.blocker_id == target.id for b in blocks):
            relationship = "blocked_me"
        else:
            friendship = await self.session.scalar(
                select(Friendship).where(
                    or_(
                        and_(
                            Friendship.requester_id == self.user.id,
                            Friendship.addressee_id == target.id,
                        ),
                        and_(
                            Friendship.requester_id == target.id,
                            Friendship.addressee_id == self.user.id,
                        ),
                    )
                )
            )
            if friendship is not None:
                if friendship.status == "accepted":
                    relationship = "friends"
                elif friendship.status == "pending":
                    friend_request_id = friendship.id
                    relationship = (
                        "outgoing_request"
                        if friendship.requester_id == self.user.id
                        else "incoming_request"
                    )

        # Личный чат (если уже существует) + превью медиа
        direct_chat_id = await self.session.scalar(
            select(Chat.id)
            .where(
                Chat.type == "direct",
                Chat.id.in_(
                    select(ChatMember.chat_id).where(ChatMember.user_id == self.user.id)
                ),
                Chat.id.in_(
                    select(ChatMember.chat_id).where(ChatMember.user_id == target.id)
                ),
            )
            .order_by(Chat.id.asc())
            .limit(1)
        )
        media_preview: list[ChatMediaItem] = []
        if direct_chat_id is not None:
            page = await self.get_chat_media(direct_chat_id, tab="media", limit=6)
            media_preview = page.items

        # Общие активные группы
        my_active_groups = select(ChatMember.chat_id).where(
            ChatMember.user_id == self.user.id,
            ChatMember.is_active.is_(True),
        )
        target_active_groups = select(ChatMember.chat_id).where(
            ChatMember.user_id == target.id,
            ChatMember.is_active.is_(True),
        )
        shared_chats = list(
            (
                await self.session.scalars(
                    select(Chat)
                    .where(
                        Chat.type == "group",
                        Chat.id.in_(my_active_groups),
                        Chat.id.in_(target_active_groups),
                    )
                    .order_by(Chat.updated_at.desc())
                )
            ).all()
        )
        common_groups: list[CommonGroupItem] = []
        if shared_chats:
            shared_ids = [c.id for c in shared_chats]
            count_rows = (
                await self.session.execute(
                    select(ChatMember.chat_id, func.count(ChatMember.id))
                    .where(
                        ChatMember.chat_id.in_(shared_ids),
                        ChatMember.is_active.is_(True),
                    )
                    .group_by(ChatMember.chat_id)
                )
            ).all()
            counts = {cid: int(cnt) for cid, cnt in count_rows}
            common_groups = [
                CommonGroupItem(
                    id=c.id,
                    title=c.title or "Группа",
                    avatar_url=c.avatar_url,
                    member_count=counts.get(c.id, 1),
                )
                for c in shared_chats
            ]

        return UserProfileResponse(
            id=target.id,
            public_id=target.public_id,
            username=target.username,
            display_name=target.display_name,
            avatar_url=target.avatar_url,
            bio=target.bio,
            online=online,
            online_status=status_text,
            relationship=relationship,
            friend_request_id=friend_request_id,
            direct_chat_id=direct_chat_id,
            common_groups=common_groups,
            media_preview=media_preview,
        )

    async def get_group_info(self, chat_id: int) -> GroupInfoResponse:
        chat = await self.get_chat(chat_id, require_active=False)
        if chat.type != "group":
            raise HTTPException(status_code=400, detail="Информация доступна только для групп.")
        membership = await self._get_group_member(chat_id, self.user.id, active_only=False)
        is_member = bool(membership and membership.is_active)

        # Если пользователь вышел — считаем состав на момент его выхода (заморозка)
        count_stmt = select(func.count(ChatMember.id)).where(ChatMember.chat_id == chat_id)
        if is_member:
            count_stmt = count_stmt.where(ChatMember.is_active.is_(True))
        elif membership and membership.left_at is not None:
            count_stmt = count_stmt.where(
                ChatMember.joined_at <= membership.left_at,
                or_(
                    ChatMember.is_active.is_(True),
                    ChatMember.left_at >= membership.left_at,
                ),
            )
        else:
            count_stmt = count_stmt.where(ChatMember.is_active.is_(True))

        member_count = int(await self.session.scalar(count_stmt) or 0)
        media_page = await self.get_chat_media(chat_id, tab="media", limit=6)

        return GroupInfoResponse(
            id=chat.id,
            title=chat.title,
            description=chat.description,
            avatar_url=chat.avatar_url,
            owner_id=chat.owner_id,
            my_role=(membership.role if (membership and membership.is_active) else "member"),  # type: ignore[arg-type]
            is_member=is_member,
            left_at=membership.left_at if membership else None,
            member_count=member_count,
            created_at=chat.created_at,
            media_preview=media_page.items,
        )