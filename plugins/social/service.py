from __future__ import annotations

import asyncio
from collections.abc import Iterable, Sequence
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from core.context import KernelContext
from core.hooks import HookResult
from models import Chat, ChatMember, Friendship, User, UserBlock
from models.base import utc_now
from plugins.social.schemas import (
    FriendRequestItem,
    FriendsResponse,
    RelationshipStatus,
    SocialUser,
)

BLOCKED_MESSAGE = "Отправка сообщений ограничена настройками приватности (ЧС)"


class SocialService:
    def __init__(self, kernel: KernelContext, session: AsyncSession) -> None:
        self.kernel = kernel
        self.session = session

    async def search(self, viewer: User, query: str) -> list[SocialUser]:
        value = query.strip()
        if not value:
            return []

        username_only = value.startswith("@")
        public_id_only = value.startswith("#")
        term = value[1:] if username_only or public_id_only else value
        if not term:
            return []

        escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        filters = [User.id != viewer.id, User.is_banned.is_(False)]
        if username_only:
            filters.append(User.username.ilike(pattern, escape="\\"))
        elif public_id_only:
            filters.append(User.public_id.ilike(pattern, escape="\\"))
        else:
            filters.append(
                or_(
                    User.username.ilike(pattern, escape="\\"),
                    User.public_id.ilike(pattern, escape="\\"),
                    User.display_name.ilike(pattern, escape="\\"),
                )
            )

        users = list(
            (
                await self.session.scalars(
                    select(User)
                    .where(*filters)
                    .order_by(User.username)
                    .limit(20)
                )
            ).all()
        )
        return await self._user_cards(viewer.id, users)

    async def friends(self, viewer: User) -> FriendsResponse:
        accepted = list(
            (
                await self.session.scalars(
                    select(Friendship)
                    .where(
                        Friendship.status == "accepted",
                        or_(
                            Friendship.requester_id == viewer.id,
                            Friendship.addressee_id == viewer.id,
                        ),
                    )
                    .order_by(Friendship.updated_at.desc(), Friendship.id.desc())
                )
            ).all()
        )
        friend_ids = list(
            dict.fromkeys(
                row.addressee_id if row.requester_id == viewer.id else row.requester_id
                for row in accepted
            )
        )
        friends_by_id = await self._users_by_id(friend_ids)
        friends = await self._user_cards(
            viewer.id,
            [friends_by_id[user_id] for user_id in friend_ids if user_id in friends_by_id],
        )

        incoming_rows = list(
            (
                await self.session.scalars(
                    select(Friendship)
                    .where(
                        Friendship.status == "pending",
                        Friendship.addressee_id == viewer.id,
                    )
                    .order_by(Friendship.created_at.desc(), Friendship.id.desc())
                )
            ).all()
        )
        outgoing_rows = list(
            (
                await self.session.scalars(
                    select(Friendship)
                    .where(
                        Friendship.status == "pending",
                        Friendship.requester_id == viewer.id,
                    )
                    .order_by(Friendship.created_at.desc(), Friendship.id.desc())
                )
            ).all()
        )
        incoming = await self._request_items(incoming_rows, viewer.id, incoming=True)
        outgoing = await self._request_items(outgoing_rows, viewer.id, incoming=False)
        return FriendsResponse(friends=friends, incoming=incoming, outgoing=outgoing)

    async def request_friend(self, viewer: User, target_user_id: int) -> dict[str, Any]:
        target = await self._active_user(target_user_id)
        if viewer.id == target.id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Нельзя отправить заявку самому себе.",
            )
        if await self._is_blocked_between(viewer.id, target.id):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Нельзя отправить заявку: один из пользователей добавил другого в ЧС.",
            )

        relations = await self._relations_between(viewer.id, target.id)
        if any(row.status == "accepted" for row in relations):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Вы уже друзья.",
            )

        incoming = next(
            (
                row
                for row in relations
                if row.requester_id == target.id
                and row.addressee_id == viewer.id
                and row.status == "pending"
            ),
            None,
        )
        if incoming is not None:
            incoming.status = "accepted"
            for relation in relations:
                if relation is not incoming:
                    await self.session.delete(relation)
            await self.session.commit()
            await self._emit_friend_accepted(target.id, viewer)
            return {
                "ok": True,
                "message": "Встречная заявка принята. Теперь вы друзья!",
                "request_id": incoming.id,
            }

        outgoing = next(
            (
                row
                for row in relations
                if row.requester_id == viewer.id
                and row.addressee_id == target.id
                and row.status == "pending"
            ),
            None,
        )
        if outgoing is not None:
            return {
                "ok": True,
                "message": "Заявка уже отправлена.",
                "request_id": outgoing.id,
            }

        existing_outgoing = next(
            (
                row
                for row in relations
                if row.requester_id == viewer.id and row.addressee_id == target.id
            ),
            None,
        )
        if existing_outgoing is None:
            outgoing = Friendship(
                requester_id=viewer.id,
                addressee_id=target.id,
                status="pending",
            )
            self.session.add(outgoing)
        else:
            existing_outgoing.status = "pending"
            existing_outgoing.created_at = utc_now()
            outgoing = existing_outgoing

        try:
            await self.session.commit()
        except IntegrityError:
            await self.session.rollback()
            relations = await self._relations_between(viewer.id, target.id)
            duplicate = next(
                (
                    row
                    for row in relations
                    if row.requester_id == viewer.id
                    and row.addressee_id == target.id
                    and row.status == "pending"
                ),
                None,
            )
            if duplicate is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Не удалось создать заявку. Обновите список и попробуйте снова.",
                )
            return {
                "ok": True,
                "message": "Заявка уже отправлена.",
                "request_id": duplicate.id,
            }

        from_user = (await self._user_cards(viewer.id, [viewer]))[0]
        await self.kernel.event_bus.emit(
            "social.friend_request_sent",
            {
                "target_user_id": target.id,
                "request_id": outgoing.id,
                "from_user": from_user.model_dump(mode="json"),
            },
        )
        return {
            "ok": True,
            "message": "Заявка в друзья отправлена.",
            "request_id": outgoing.id,
        }

    async def respond_to_request(
        self,
        viewer: User,
        request_id: int,
        action: str,
    ) -> dict[str, Any]:
        request = await self.session.scalar(
            select(Friendship).where(
                Friendship.id == request_id,
                Friendship.addressee_id == viewer.id,
                Friendship.status == "pending",
            )
        )
        if request is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Входящая заявка не найдена.",
            )

        if action == "accept":
            sender = await self._active_user(request.requester_id)
            request.status = "accepted"
            await self.session.commit()
            await self._emit_friend_accepted(sender.id, viewer)
            return {"ok": True, "message": "Теперь вы друзья!", "request_id": request.id}

        request.status = "declined"
        await self.session.commit()
        return {"ok": True, "message": "Заявка отклонена.", "request_id": request.id}

    async def remove_friend(self, viewer: User, user_id: int) -> dict[str, Any]:
        if viewer.id == user_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Нельзя удалить самого себя из друзей.",
            )
        relations = await self._relations_between(viewer.id, user_id)
        removable = [
            row
            for row in relations
            if row.status == "accepted"
            or (
                row.status == "pending"
                and row.requester_id == viewer.id
                and row.addressee_id == user_id
            )
        ]
        if not removable:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Дружба или исходящая заявка не найдена.",
            )
        for row in removable:
            await self.session.delete(row)
        await self.session.commit()
        return {"ok": True, "message": "Связь удалена."}

    async def block_user(self, viewer: User, user_id: int) -> dict[str, Any]:
        target = await self._active_user(user_id)
        if viewer.id == target.id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Нельзя добавить самого себя в черный список.",
            )
        existing = await self.session.scalar(
            select(UserBlock).where(
                UserBlock.blocker_id == viewer.id,
                UserBlock.blocked_id == target.id,
            )
        )
        relations = await self._relations_between(viewer.id, target.id)
        for relation in relations:
            await self.session.delete(relation)
        if existing is None:
            self.session.add(UserBlock(blocker_id=viewer.id, blocked_id=target.id))
        try:
            await self.session.commit()
        except IntegrityError:
            await self.session.rollback()
            block_id = await self.session.scalar(
                select(UserBlock.id).where(
                    UserBlock.blocker_id == viewer.id,
                    UserBlock.blocked_id == target.id,
                )
            )
            if block_id is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Не удалось обновить черный список. Попробуйте снова.",
                )
            return {"ok": True, "message": "Пользователь уже в черном списке."}
        message = (
            "Пользователь уже в черном списке."
            if existing is not None
            else "Пользователь добавлен в черный список."
        )
        return {"ok": True, "message": message}

    async def unblock_user(self, viewer: User, user_id: int) -> dict[str, Any]:
        block = await self.session.scalar(
            select(UserBlock).where(
                UserBlock.blocker_id == viewer.id,
                UserBlock.blocked_id == user_id,
            )
        )
        if block is not None:
            await self.session.delete(block)
            await self.session.commit()
        return {"ok": True, "message": "Блокировка снята."}

    async def blocked_users(self, viewer: User) -> list[SocialUser]:
        blocks = list(
            (
                await self.session.scalars(
                    select(UserBlock)
                    .where(UserBlock.blocker_id == viewer.id)
                    .order_by(UserBlock.created_at.desc(), UserBlock.id.desc())
                )
            ).all()
        )
        users_by_id = await self._users_by_id(
            (row.blocked_id for row in blocks),
            include_banned=True,
        )
        return await self._user_cards(
            viewer.id,
            [users_by_id[row.blocked_id] for row in blocks if row.blocked_id in users_by_id],
        )

    async def _emit_friend_accepted(self, recipient_id: int, user: User) -> None:
        card = (await self._user_cards(user.id, [user]))[0]
        await self.kernel.event_bus.emit(
            "social.friendship_accepted",
            {
                "recipient_id": recipient_id,
                "user": card.model_dump(mode="json"),
            },
        )

    async def _request_items(
        self,
        requests: Sequence[Friendship],
        viewer_id: int,
        *,
        incoming: bool,
    ) -> list[FriendRequestItem]:
        user_ids = {
            row.requester_id if incoming else row.addressee_id
            for row in requests
        }
        users_by_id = await self._users_by_id(user_ids)
        cards = await self._user_cards(
            viewer_id,
            [users_by_id[user_id] for user_id in user_ids if user_id in users_by_id],
        )
        cards_by_id = {card.id: card for card in cards}
        return [
            FriendRequestItem(
                request_id=row.id,
                user=cards_by_id[user_id],
                created_at=row.created_at,
            )
            for row in requests
            if (user_id := row.requester_id if incoming else row.addressee_id)
            in cards_by_id
        ]

    async def _user_cards(self, viewer_id: int, users: Sequence[User]) -> list[SocialUser]:
        if not users:
            return []
        user_ids = [user.id for user in users]
        relationships = await self._relationship_statuses(viewer_id, user_ids)
        online_values = await asyncio.gather(
            *(self.kernel.cache.exists(f"online:user:{user.id}") for user in users)
        )
        return [
            SocialUser(
                id=user.id,
                public_id=user.public_id,
                username=user.username,
                display_name=user.display_name,
                avatar_url=user.avatar_url,
                bio=user.bio,
                is_online=is_online,
                last_seen_at=user.last_seen_at,
                relationship=relationships.get(user.id, "none"),
            )
            for user, is_online in zip(users, online_values)
        ]

    async def _relationship_statuses(
        self,
        viewer_id: int,
        user_ids: Sequence[int],
    ) -> dict[int, RelationshipStatus]:
        ids = tuple(set(user_ids) - {viewer_id})
        if not ids:
            return {}
        states: dict[int, RelationshipStatus] = {
            user_id: "none" for user_id in ids
        }
        blocks = (
            await self.session.scalars(
                select(UserBlock).where(
                    or_(
                        and_(
                            UserBlock.blocker_id == viewer_id,
                            UserBlock.blocked_id.in_(ids),
                        ),
                        and_(
                            UserBlock.blocked_id == viewer_id,
                            UserBlock.blocker_id.in_(ids),
                        ),
                    )
                )
            )
        ).all()
        for block in blocks:
            other_id = (
                block.blocked_id if block.blocker_id == viewer_id else block.blocker_id
            )
            if block.blocker_id == viewer_id or states[other_id] == "none":
                states[other_id] = (
                    "blocked_by_me" if block.blocker_id == viewer_id else "blocked_me"
                )

        relations = (
            await self.session.scalars(
                select(Friendship).where(
                    or_(
                        and_(
                            Friendship.requester_id == viewer_id,
                            Friendship.addressee_id.in_(ids),
                        ),
                        and_(
                            Friendship.addressee_id == viewer_id,
                            Friendship.requester_id.in_(ids),
                        ),
                    )
                )
            )
        ).all()
        for relation in relations:
            other_id = (
                relation.addressee_id
                if relation.requester_id == viewer_id
                else relation.requester_id
            )
            if states[other_id] != "none":
                continue
            if relation.status == "accepted":
                states[other_id] = "friends"
            elif relation.status == "pending":
                states[other_id] = (
                    "outgoing_request"
                    if relation.requester_id == viewer_id
                    else "incoming_request"
                )
        return states

    async def _users_by_id(
        self,
        user_ids: Iterable[int],
        *,
        include_banned: bool = False,
    ) -> dict[int, User]:
        ids = tuple(set(user_ids))
        if not ids:
            return {}
        statement = select(User).where(User.id.in_(ids))
        if not include_banned:
            statement = statement.where(User.is_banned.is_(False))
        users = (await self.session.scalars(statement)).all()
        return {user.id: user for user in users}

    async def _active_user(self, user_id: int) -> User:
        user = await self.session.get(User, user_id)
        if user is None or user.is_banned:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Пользователь не найден.",
            )
        return user

    async def _relations_between(self, first_id: int, second_id: int) -> list[Friendship]:
        return list(
            (
                await self.session.scalars(
                    select(Friendship).where(
                        or_(
                            and_(
                                Friendship.requester_id == first_id,
                                Friendship.addressee_id == second_id,
                            ),
                            and_(
                                Friendship.requester_id == second_id,
                                Friendship.addressee_id == first_id,
                            ),
                        )
                    )
                )
            ).all()
        )

    async def _is_blocked_between(self, first_id: int, second_id: int) -> bool:
        block_id = await self.session.scalar(
            select(UserBlock.id)
            .where(
                or_(
                    and_(
                        UserBlock.blocker_id == first_id,
                        UserBlock.blocked_id == second_id,
                    ),
                    and_(
                        UserBlock.blocker_id == second_id,
                        UserBlock.blocked_id == first_id,
                    ),
                )
            )
            .limit(1)
        )
        return block_id is not None


async def before_message_send(
    context: dict[str, Any],
    kernel: KernelContext,
) -> dict[str, Any] | HookResult:
    def parse_id(value: Any) -> int | None:
        if isinstance(value, bool):
            return None
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            return None
        return parsed if parsed > 0 else None

    sender_id = parse_id(context.get("sender_id", context.get("user_id")))
    if sender_id is None:
        return context

    chat_data = context.get("chat")
    chat_id = parse_id(context.get("chat_id"))
    chat_type = context.get("chat_type")
    if isinstance(chat_data, dict):
        chat_type = chat_type or chat_data.get("type")
        chat_id = chat_id or parse_id(chat_data.get("id"))

    recipient_id = next(
        (
            parsed
            for key in ("recipient_id", "receiver_id", "target_user_id", "to_user_id")
            if (parsed := parse_id(context.get(key))) is not None
        ),
        None,
    )
    if recipient_id is None:
        recipients = context.get("recipient_ids")
        if isinstance(recipients, (list, tuple, set)):
            recipient_id = next(
                (
                    parsed
                    for value in recipients
                    if (parsed := parse_id(value)) is not None
                    and parsed != sender_id
                ),
                None,
            )

    if chat_type is not None and chat_type != "direct":
        return context
    if chat_id is not None and chat_type is None:
        async with kernel.db_session_factory() as session:
            chat = await session.get(Chat, chat_id)
            if chat is None:
                return context
            chat_type = chat.type
            if chat_type != "direct":
                return context

    if recipient_id is None and chat_id is not None:
        async with kernel.db_session_factory() as session:
            members = (
                await session.scalars(
                    select(ChatMember.user_id).where(
                        ChatMember.chat_id == chat_id,
                        ChatMember.user_id != sender_id,
                    )
                )
            ).all()
            recipient_id = next(iter(members), None)

    if recipient_id is None or recipient_id == sender_id:
        return context
    async with kernel.db_session_factory() as session:
        block_id = await session.scalar(
            select(UserBlock.id)
            .where(
                or_(
                    and_(
                        UserBlock.blocker_id == sender_id,
                        UserBlock.blocked_id == recipient_id,
                    ),
                    and_(
                        UserBlock.blocker_id == recipient_id,
                        UserBlock.blocked_id == sender_id,
                    ),
                )
            )
            .limit(1)
        )
    if block_id is not None:
        return HookResult(
            context=context,
            allowed=False,
            reason=BLOCKED_MESSAGE,
            blocked_by="social",
        )
    return context
