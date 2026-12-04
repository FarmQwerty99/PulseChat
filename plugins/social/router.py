from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, Path, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import WebSocketException
from sqlalchemy.ext.asyncio import AsyncSession

from core.context import KernelContext
from core.database import get_db
from models import User
from plugins.auth.dependencies import get_current_user, get_current_user_ws
from plugins.social.schemas import (
    BlockedUsersResponse,
    FriendRequestCreate,
    FriendRequestRespond,
    FriendsResponse,
    SocialMutationResponse,
    SocialUser,
)
from plugins.social.service import SocialService

router = APIRouter()


def _kernel(request: Request) -> KernelContext:
    return request.app.state.kernel


@router.get("/search", response_model=list[SocialUser])
async def search_users(
    request: Request,
    q: str = Query(min_length=1, max_length=80),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> list[SocialUser]:
    return await SocialService(_kernel(request), session).search(user, q)


@router.post("/friends/request", response_model=SocialMutationResponse)
async def request_friend(
    payload: FriendRequestCreate,
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> SocialMutationResponse:
    result = await SocialService(_kernel(request), session).request_friend(
        user,
        payload.target_user_id,
    )
    return SocialMutationResponse(**result)


@router.post("/friends/respond", response_model=SocialMutationResponse)
async def respond_to_friend_request(
    payload: FriendRequestRespond,
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> SocialMutationResponse:
    result = await SocialService(_kernel(request), session).respond_to_request(
        user,
        payload.request_id,
        payload.action,
    )
    return SocialMutationResponse(**result)


@router.delete("/friends/{user_id}", response_model=SocialMutationResponse)
async def remove_friend(
    request: Request,
    user_id: int = Path(gt=0),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> SocialMutationResponse:
    result = await SocialService(_kernel(request), session).remove_friend(user, user_id)
    return SocialMutationResponse(**result)


@router.get("/friends", response_model=FriendsResponse)
async def list_friends(
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> FriendsResponse:
    return await SocialService(_kernel(request), session).friends(user)


@router.post("/block/{user_id}", response_model=SocialMutationResponse)
async def block_user(
    request: Request,
    user_id: int = Path(gt=0),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> SocialMutationResponse:
    result = await SocialService(_kernel(request), session).block_user(user, user_id)
    return SocialMutationResponse(**result)


@router.delete("/block/{user_id}", response_model=SocialMutationResponse)
async def unblock_user(
    request: Request,
    user_id: int = Path(gt=0),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> SocialMutationResponse:
    result = await SocialService(_kernel(request), session).unblock_user(user, user_id)
    return SocialMutationResponse(**result)


@router.get("/blocked", response_model=BlockedUsersResponse)
async def list_blocked(
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> BlockedUsersResponse:
    blocked = await SocialService(_kernel(request), session).blocked_users(user)
    return BlockedUsersResponse(blocked=blocked)


@router.websocket("/ws")
async def social_events(
    websocket: WebSocket,
    user: User = Depends(get_current_user_ws),
    session: AsyncSession = Depends(get_db),
) -> None:
    kernel = websocket.app.state.kernel
    await kernel.ws_manager.connect(user.id, websocket)
    try:
        while True:
            try:
                await asyncio.wait_for(websocket.receive_text(), timeout=20)
            except TimeoutError:
                try:
                    await get_current_user_ws(websocket, session)
                except WebSocketException:
                    await websocket.close(code=1008, reason="Сессия завершена.")
                    break
                await websocket.send_json({"type": "social.heartbeat"})
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        await kernel.ws_manager.disconnect(user.id, websocket)
