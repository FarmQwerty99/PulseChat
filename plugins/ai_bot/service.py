from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Any

from sqlalchemy import delete, func, select

from core.context import KernelContext
from models import Chat, ChatMember, Message, User

logger = logging.getLogger(__name__)
WELCOME_MESSAGE = (
    "Привет! Я твой персональный ИИ-ассистент на базе Gemini. Помогу разобраться "
    "с кодом, учебой, идеями или просто поболтаю. Пиши в любое время!"
)
NO_API_KEY_MESSAGE = (
    "Gemini API пока не подключен в настройках сервера. Администратор может "
    "добавить GEMINI_API_KEY, и тогда я смогу отвечать на вопросы."
)
GENERATION_ERROR_MESSAGE = (
    "Сейчас не удалось получить ответ от Gemini. Попробуй ещё раз немного позже."
)
_USER_LOCKS: dict[tuple[int, int], asyncio.Lock] = {}


def _lock_for(user_id: int) -> asyncio.Lock:
    loop_id = id(asyncio.get_running_loop())
    return _USER_LOCKS.setdefault((loop_id, user_id), asyncio.Lock())


async def ensure_personal_chat(kernel: KernelContext, user_id: int) -> int | None:
    async with _lock_for(user_id):
        async with kernel.db_session_factory() as session:
            user = await session.get(User, user_id)
            if user is None or user.is_banned:
                return None
            changed = False
            chat = await session.scalar(
                select(Chat)
                .where(Chat.type == "ai_personal", Chat.owner_id == user_id)
                .order_by(Chat.id)
                .limit(1)
            )
            if chat is None:
                changed = True
                chat = Chat(
                    type="ai_personal",
                    title="Gemini AI",
                    avatar_url="ai://gemini",
                    owner_id=user_id,
                )
                session.add(chat)
                await session.flush()
                session.add(ChatMember(chat_id=chat.id, user_id=user_id, role="owner"))
                await session.flush()
            else:
                members = list(
                    (
                        await session.scalars(
                            select(ChatMember).where(ChatMember.chat_id == chat.id)
                        )
                    ).all()
                )
                for member in members:
                    if member.user_id != user_id:
                        await session.delete(member)
                        changed = True
                if not any(member.user_id == user_id for member in members):
                    session.add(ChatMember(chat_id=chat.id, user_id=user_id, role="owner"))
                    changed = True

            message_count = await session.scalar(
                select(func.count(Message.id)).where(Message.chat_id == chat.id)
            )
            if not message_count:
                changed = True
                session.add(
                    Message(
                        chat_id=chat.id,
                        sender_id=None,
                        sender_type="ai",
                        content=WELCOME_MESSAGE,
                        msg_type="text",
                    )
                )
            await session.commit()
            chat_id = chat.id
    if changed:
        await kernel.cache.delete_many(
            [
                f"chat:list:v1:{user_id}",
                f"chat:messages:v1:{chat_id}:{user_id}:first50",
            ]
        )
    return chat_id


async def _owned_personal_chat(kernel: KernelContext, chat_id: int) -> tuple[int, list[Message]] | None:
    async with kernel.db_session_factory() as session:
        chat = await session.get(Chat, chat_id)
        if chat is None or chat.type != "ai_personal" or chat.owner_id is None:
            return None
        member_ids = list(
            (
                await session.scalars(
                    select(ChatMember.user_id).where(ChatMember.chat_id == chat_id)
                )
            ).all()
        )
        if member_ids != [chat.owner_id]:
            return None
        history = list(
            (
                await session.scalars(
                    select(Message)
                    .where(Message.chat_id == chat_id)
                    .order_by(Message.id.desc())
                    .limit(15)
                )
            ).all()
        )
        history.reverse()
        return chat.owner_id, history


async def clear_personal_history(kernel: KernelContext, user_id: int) -> bool:
    async with kernel.db_session_factory() as session:
        chat = await session.scalar(
            select(Chat)
            .where(Chat.type == "ai_personal", Chat.owner_id == user_id)
            .order_by(Chat.id)
            .limit(1)
        )
        if chat is None:
            return False
        chat_id = chat.id
        member_ids = list(
            (
                await session.scalars(
                    select(ChatMember.user_id).where(ChatMember.chat_id == chat.id)
                )
            ).all()
        )
        if member_ids != [user_id]:
            return False
        await session.execute(delete(Message).where(Message.chat_id == chat.id))
        await session.commit()
        chat_id = chat.id
    await kernel.cache.delete_many(
        [
            f"chat:list:v1:{user_id}",
            f"chat:messages:v1:{chat_id}:{user_id}:first50",
        ]
    )
    await kernel.ws_manager.send_personal(
        user_id,
        {"type": "ai.history.cleared", "chat_id": chat_id},
    )
    return True


async def _gemini_deltas(
    kernel: KernelContext,
    history: list[Message],
) -> AsyncIterator[str]:
    api_key = kernel.settings.gemini_api_key
    if api_key is None or not api_key.get_secret_value().strip():
        yield NO_API_KEY_MESSAGE
        return
    client: Any | None = None
    try:
        from google import genai

        client = genai.Client(api_key=api_key.get_secret_value())
        contents = [
            {
                "role": "model" if item.sender_type == "ai" else "user",
                "parts": [{"text": item.content or ""}],
            }
            for item in history
            if not item.is_deleted_for_all
            and item.content
            and item.msg_type == "text"
        ]
        stream = await client.aio.models.generate_content_stream(
            model="gemini-3.5-flash-lite",
            contents=contents,
        )
        yielded = False
        async for chunk in stream:
            text = getattr(chunk, "text", None)
            if text:
                yielded = True
                yield text
        if not yielded:
            yield GENERATION_ERROR_MESSAGE
    except Exception:
        logger.exception("Gemini response generation failed", extra={"module_context": "ai_bot"})
        yield GENERATION_ERROR_MESSAGE
    finally:
        if client is not None:
            close = getattr(client.aio, "aclose", None)
            if callable(close):
                try:
                    await close()
                except Exception:
                    logger.exception(
                        "Gemini client close failed",
                        extra={"module_context": "ai_bot"},
                    )


async def generate_reply(kernel: KernelContext, event: dict[str, Any]) -> None:
    try:
        chat_id = int(event["chat_id"])
    except (KeyError, TypeError, ValueError):
        return
    ownership = await _owned_personal_chat(kernel, chat_id)
    if ownership is None:
        return
    owner_id, history = ownership
    sender_id = event.get("sender_id")
    if sender_id != owner_id or event.get("sender_type") != "user":
        return

    stream_id = str(uuid.uuid4())
    await kernel.ws_manager.send_personal(
        owner_id,
        {"type": "ai.stream.start", "chat_id": chat_id, "stream_id": stream_id},
    )
    response_parts: list[str] = []
    try:
        async for delta in _gemini_deltas(kernel, history):
            response_parts.append(delta)
            await kernel.ws_manager.send_personal(
                owner_id,
                {
                    "type": "ai.stream.chunk",
                    "chat_id": chat_id,
                    "stream_id": stream_id,
                    "delta": delta,
                },
            )
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("AI stream failed", extra={"module_context": "ai_bot"})
        if not response_parts:
            response_parts.append(GENERATION_ERROR_MESSAGE)

    response_text = "".join(response_parts).strip() or GENERATION_ERROR_MESSAGE
    async with kernel.db_session_factory() as session:
        chat = await session.get(Chat, chat_id)
        if chat is None or chat.type != "ai_personal" or chat.owner_id != owner_id:
            return
        member_ids = list(
            (
                await session.scalars(
                    select(ChatMember.user_id).where(ChatMember.chat_id == chat_id)
                )
            ).all()
        )
        if member_ids != [owner_id]:
            return
        answer = Message(
            chat_id=chat_id,
            sender_id=None,
            sender_type="ai",
            content=response_text,
            msg_type="text",
        )
        session.add(answer)
        await session.commit()
        await session.refresh(answer)
        await kernel.cache.delete_many(
            [
                f"chat:list:v1:{owner_id}",
                f"chat:messages:v1:{chat_id}:{owner_id}:first50",
            ]
        )
        message = {
            "id": answer.id,
            "chat_id": chat_id,
            "sender_id": None,
            "sender_type": "ai",
            "content": answer.content,
            "msg_type": answer.msg_type,
            "media_url": answer.media_url,
            "media_meta": answer.media_meta,
            "reply_to_id": answer.reply_to_id,
            "reply_to": None,
            "is_edited": answer.is_edited,
            "is_deleted_for_all": answer.is_deleted_for_all,
            "created_at": answer.created_at.isoformat(),
        }
    await kernel.ws_manager.send_personal(
        owner_id,
        {
            "type": "ai.stream.end",
            "chat_id": chat_id,
            "stream_id": stream_id,
            "message": message,
        },
    )
    await kernel.ws_manager.send_personal(
        owner_id,
        {"type": "chat.message.new", "message": message},
    )
