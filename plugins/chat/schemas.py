from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class UserSummary(BaseModel):
    id: int
    display_name: str
    username: str
    avatar_url: str | None = None


class ReplySummary(BaseModel):
    id: int
    sender_id: int | None
    sender_type: str
    content: str | None
    is_deleted_for_all: bool


class MessageResponse(BaseModel):
    id: int
    chat_id: int
    sender_id: int | None
    sender_type: Literal["user", "ai", "system"]
    sender: UserSummary | None = None
    content: str | None
    msg_type: str
    media_url: str | None
    media_meta: dict[str, Any] | None
    reply_to_id: int | None
    reply_to: ReplySummary | None = None
    is_edited: bool
    is_deleted_for_all: bool
    created_at: datetime


class ChatListItem(BaseModel):
    id: int
    type: Literal["direct", "group", "ai_personal"]
    title: str | None
    description: str | None = None
    avatar_url: str | None
    owner_id: int | None
    peer: UserSummary | None = None
    member_count: int | None = None
    online: bool = False
    online_status: str | None = None
    latest_message: MessageResponse | None = None
    updated_at: datetime


class ChatListResponse(BaseModel):
    chats: list[ChatListItem]


class MessagePage(BaseModel):
    messages: list[MessageResponse]
    has_more: bool


class MessageCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str = Field(default="", max_length=10_000)
    message_type: Literal["text", "image", "video", "voice", "sticker"] = "text"
    media_url: str | None = Field(default=None, max_length=2_048)
    media_meta: dict[str, Any] | None = None
    reply_to_id: int | None = Field(default=None, gt=0)


class MessageUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=1, max_length=10_000)


class ChatMutationResponse(BaseModel):
    ok: bool = True
    chat: ChatListItem | None = None
    message: MessageResponse | None = None
    detail: str | None = None

class GroupCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=300)
    member_ids: list[int] = Field(min_length=1, max_length=50)
class GroupUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=300)
class GroupMemberAdd(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_ids: list[int] = Field(min_length=1, max_length=50)

class GroupMemberItem(BaseModel):
    user: UserSummary
    role: Literal["owner", "admin", "member"]
    online: bool = False
    joined_at: datetime


class GroupMembersResponse(BaseModel):
    chat_id: int
    members: list[GroupMemberItem]

class GroupMemberRoleUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["admin", "member"]