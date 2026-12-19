from __future__ import annotations

import asyncio
import json
from typing import Any, Literal

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    Path,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.exceptions import HTTPException, WebSocketException
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from core.context import KernelContext
from core.database import get_db
from models import User
from plugins.auth.dependencies import get_current_user, get_current_user_ws
from plugins.chat.schemas import (
    ChatListResponse,
    ChatMutationResponse,
    GroupCreate,
    GroupMemberAdd,
    GroupMemberRoleUpdate,
    GroupMembersResponse,
    GroupUpdate,
    MessageCreate,
    MessagePage,
    MessageResponse,
    MessageUpdate,ChatMediaPage, GroupInfoResponse, UserProfileResponse
)
from plugins.chat.service import ChatService

router = APIRouter()


def _service(request: Request, session: AsyncSession, user: User) -> ChatService:
    return ChatService(request.app.state.kernel, session, user)


@router.get("/list", response_model=ChatListResponse)
async def list_chats(
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> ChatListResponse:
    return ChatListResponse(chats=await _service(request, session, user).list_chats())


@router.post("/direct/{target_user_id}", response_model=ChatMutationResponse)
async def open_direct_chat(
    request: Request,
    target_user_id: int = Path(gt=0),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> ChatMutationResponse:
    chat = await _service(request, session, user).create_direct(target_user_id)
    return ChatMutationResponse(chat=chat)
@router.post("/groups", response_model=ChatMutationResponse)
async def create_group_chat(
    payload: GroupCreate,
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> ChatMutationResponse:
    chat = await _service(request, session, user).create_group(
        payload.title,
        payload.member_ids,
        description=payload.description,
    )
    return ChatMutationResponse(chat=chat)

@router.patch("/{chat_id}", response_model=ChatMutationResponse)
async def update_group_chat(
    payload: GroupUpdate,
    request: Request,
    chat_id: int = Path(gt=0),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> ChatMutationResponse:
    chat = await _service(request, session, user).update_group(
        chat_id,
        title=payload.title,
        description=payload.description,
        avatar_url=payload.avatar_url,
    )
    return ChatMutationResponse(chat=chat)
@router.get("/{chat_id}/members", response_model=GroupMembersResponse)
async def get_group_members(
    request: Request,
    chat_id: int = Path(gt=0),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> GroupMembersResponse:
    members = await _service(request, session, user).list_group_members(chat_id)
    return GroupMembersResponse(chat_id=chat_id, members=members)


@router.post("/{chat_id}/members", response_model=GroupMembersResponse)
async def add_group_members(
    payload: GroupMemberAdd,
    request: Request,
    chat_id: int = Path(gt=0),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> GroupMembersResponse:
    members = await _service(request, session, user).add_group_members(
        chat_id,
        payload.user_ids,
    )
    return GroupMembersResponse(chat_id=chat_id, members=members)


@router.delete("/{chat_id}/members/{target_user_id}")
async def remove_group_member(
    request: Request,
    chat_id: int = Path(gt=0),
    target_user_id: int = Path(gt=0),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    return await _service(request, session, user).remove_group_member(
        chat_id,
        target_user_id,
    )
@router.patch("/{chat_id}/members/{target_user_id}/role", response_model=GroupMembersResponse)
async def change_group_member_role(
    payload: GroupMemberRoleUpdate,
    request: Request,
    chat_id: int = Path(gt=0),
    target_user_id: int = Path(gt=0),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> GroupMembersResponse:
    members = await _service(request, session, user).change_group_member_role(
        chat_id,
        target_user_id,
        payload.role,
    )
    return GroupMembersResponse(chat_id=chat_id, members=members)

@router.get("/{chat_id}/messages", response_model=MessagePage)
async def get_messages(
    request: Request,
    chat_id: int = Path(gt=0),
    before_id: int | None = Query(default=None, gt=0),
    limit: int = Query(default=50, ge=1, le=100),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> MessagePage:
    return await _service(request, session, user).messages(chat_id, before_id, limit)


@router.post("/{chat_id}/messages", response_model=MessageResponse)
async def send_message(
    payload: MessageCreate,
    request: Request,
    background_tasks: BackgroundTasks,
    chat_id: int = Path(gt=0),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> MessageResponse:
    return await _service(request, session, user).send_message(
        chat_id,
        payload.content,
        message_type=payload.message_type,
        media_url=payload.media_url,
        media_meta=payload.media_meta,
        reply_to_id=payload.reply_to_id,
        background_tasks=background_tasks,
    )


@router.patch("/messages/{message_id}", response_model=MessageResponse)
async def edit_message(
    payload: MessageUpdate,
    request: Request,
    message_id: int = Path(gt=0),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> MessageResponse:
    return await _service(request, session, user).edit_message(
        message_id,
        payload.content,
    )


@router.delete("/messages/{message_id}")
async def delete_message(
    request: Request,
    message_id: int = Path(gt=0),
    scope: Literal["me", "all"] = Query(),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    return await _service(request, session, user).delete_message(message_id, scope)
@router.get("/users/{user_id}/profile", response_model=UserProfileResponse)
async def get_user_profile(
    request: Request,
    user_id: int = Path(gt=0),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> UserProfileResponse:
    return await _service(request, session, user).get_user_profile(user_id)


@router.get("/{chat_id}/info", response_model=GroupInfoResponse)
async def get_group_info(
    request: Request,
    chat_id: int = Path(gt=0),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> GroupInfoResponse:
    return await _service(request, session, user).get_group_info(chat_id)


@router.get("/{chat_id}/media", response_model=ChatMediaPage)
async def get_chat_media(
    request: Request,
    chat_id: int = Path(gt=0),
    tab: Literal["media", "links", "audio"] = Query(default="media"),
    before_id: int | None = Query(default=None, gt=0),
    limit: int = Query(default=30, ge=1, le=100),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> ChatMediaPage:
    return await _service(request, session, user).get_chat_media(
        chat_id,
        tab=tab,
        before_id=before_id,
        limit=limit,
    )


@router.post("/{chat_id}/clear")
async def clear_chat_history(
    request: Request,
    chat_id: int = Path(gt=0),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    return await _service(request, session, user).clear_chat_for_me(chat_id)

@router.websocket("/ws")
async def chat_events(
    websocket: WebSocket,
    user: User = Depends(get_current_user_ws),
    session: AsyncSession = Depends(get_db),
) -> None:
    kernel: KernelContext = websocket.app.state.kernel
    await kernel.ws_manager.connect(user.id, websocket)
    service = ChatService(kernel, session, user)
    try:
        while True:
            try:
                raw_message = await asyncio.wait_for(websocket.receive_text(), timeout=20)
            except TimeoutError:
                try:
                    await get_current_user_ws(websocket, session)
                except WebSocketException:
                    await websocket.close(code=1008, reason="Сессия завершена.")
                    break
                await websocket.send_json({"type": "chat.heartbeat"})
                continue

            try:
                payload = json.loads(raw_message)
            except json.JSONDecodeError:
                await websocket.send_json(
                    {"type": "chat.error", "detail": "Некорректный формат события."}
                )
                continue
            if not isinstance(payload, dict):
                await websocket.send_json(
                    {"type": "chat.error", "detail": "Ожидался объект события."}
                )
                continue

            try:
                if payload.get("type") == "chat.typing":
                    chat_id = int(payload["chat_id"])
                    chat = await service.get_chat(chat_id)
                    await kernel.cache.set(
                        f"chat:typing:{chat_id}:{user.id}",
                        True,
                        ttl=4,
                    )
                    recipients = [
                        user_id
                        for user_id in await service.participant_ids(chat)
                        if user_id != user.id
                    ]
                    await kernel.ws_manager.send_to_many(
                        recipients,
                        {
                            "type": "chat.typing",
                            "chat_id": chat_id,
                            "user_id": user.id,
                            "user": {
                                "id": user.id,
                                "display_name": user.display_name,
                                "avatar_url": user.avatar_url,
                            },
                        },
                    )
                elif payload.get("type") == "chat.typing.stop":
                    chat_id = int(payload["chat_id"])
                    chat = await service.get_chat(chat_id)
                    await kernel.cache.delete(f"chat:typing:{chat_id}:{user.id}")
                    recipients = [
                        user_id
                        for user_id in await service.participant_ids(chat)
                        if user_id != user.id
                    ]
                    await kernel.ws_manager.send_to_many(
                        recipients,
                        {"type": "chat.typing.stop", "chat_id": chat_id, "user_id": user.id},
                    )
                elif payload.get("type") == "chat.voice_recording":
                    chat_id = int(payload["chat_id"])
                    chat = await service.get_chat(chat_id)
                    recipients = [
                        user_id
                        for user_id in await service.participant_ids(chat)
                        if user_id != user.id
                    ]
                    await kernel.ws_manager.send_to_many(
                        recipients,
                        {
                            "type": "chat.voice_recording",
                            "chat_id": chat_id,
                            "user_id": user.id,
                            "user": {
                                "id": user.id,
                                "display_name": user.display_name,
                                "avatar_url": user.avatar_url,
                            },
                        },
                    )
                elif payload.get("type") == "chat.voice_recording.stop":
                    chat_id = int(payload["chat_id"])
                    chat = await service.get_chat(chat_id)
                    recipients = [
                        user_id
                        for user_id in await service.participant_ids(chat)
                        if user_id != user.id
                    ]
                    await kernel.ws_manager.send_to_many(
                        recipients,
                        {"type": "chat.voice_recording.stop", "chat_id": chat_id, "user_id": user.id},
                    )
                elif payload.get("type") == "chat.message.send":
                    request_data = MessageCreate.model_validate(
                        {
                            "content": payload.get("content", ""),
                            "message_type": payload.get("message_type", "text"),
                            "media_url": payload.get("media_url"),
                            "media_meta": payload.get("media_meta"),
                            "reply_to_id": payload.get("reply_to_id"),
                        }
                    )
                    chat_id = int(payload["chat_id"])
                    response = await service.send_message(
                        chat_id,
                        request_data.content,
                        message_type=request_data.message_type,
                        media_url=request_data.media_url,
                        media_meta=request_data.media_meta,
                        reply_to_id=request_data.reply_to_id,
                    )
                    await websocket.send_json(
                        {
                            "type": "chat.message.ack",
                            "message": response.model_dump(mode="json"),
                        }
                    )
                else:
                    await websocket.send_json(
                        {"type": "chat.error", "detail": "Неизвестный тип события."}
                    )
            except HTTPException as exc:
                await websocket.send_json(
                    {"type": "chat.error", "detail": str(exc.detail)}
                )
            except (KeyError, TypeError, ValueError, ValidationError) as exc:
                await websocket.send_json(
                    {"type": "chat.error", "detail": str(exc)[:300]}
                )
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        await kernel.ws_manager.disconnect(user.id, websocket)
