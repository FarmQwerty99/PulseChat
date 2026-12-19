from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator


def validate_group_avatar_url(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned or any(ch.isspace() for ch in cleaned):
        raise ValueError("avatar_url должен быть корректным относительным путём /media/... или https:// URL.")
    if cleaned.startswith("/media/"):
        parsed = urlsplit(cleaned)
        if parsed.scheme or parsed.netloc or len(cleaned) <= len("/media/"):
            raise ValueError("Некорректный относительный путь avatar_url.")
        if ".." in parsed.path.split("/"):
            raise ValueError("Некорректный путь avatar_url.")
        return cleaned
    if cleaned.startswith("https://"):
        parsed = urlsplit(cleaned)
        if parsed.scheme != "https" or not parsed.netloc:
            raise ValueError("Некорректный https:// URL для avatar_url.")
        return cleaned
    raise ValueError("avatar_url должен начинаться с /media/ или https://.")


class UserSummary(BaseModel):
    id: int
    display_name: str
    username: str
    avatar_url: str | None = None
    equipped_cosmetics: dict[str, dict[str, Any]] = Field(default_factory=dict)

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
    is_member: bool = True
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
    avatar_url: str | None = Field(default=None, max_length=2_048)

    @field_validator("avatar_url")
    @classmethod
    def validate_avatar_url(cls, value: str | None) -> str | None:
        return validate_group_avatar_url(value)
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

class CommonGroupItem(BaseModel):
    id: int
    title: str
    avatar_url: str | None = None
    member_count: int


class ChatMediaItem(BaseModel):
    id: int
    msg_type: str
    media_url: str | None = None
    media_meta: dict[str, Any] | None = None
    content: str | None = None
    links: list[str] = Field(default_factory=list)
    sender_name: str | None = None
    created_at: datetime


class ChatMediaPage(BaseModel):
    items: list[ChatMediaItem]
    has_more: bool


class UserProfileResponse(BaseModel):
    id: int
    public_id: str
    username: str
    display_name: str
    avatar_url: str | None = None
    bio: str | None = None
    online: bool = False
    online_status: str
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
    direct_chat_id: int | None = None
    equipped_cosmetics: dict[str, dict[str, Any]] = Field(default_factory=dict)
    common_groups: list[CommonGroupItem] = Field(default_factory=list)
    media_preview: list[ChatMediaItem] = Field(default_factory=list)
class GroupInfoResponse(BaseModel):
    id: int
    title: str | None = None
    description: str | None = None
    avatar_url: str | None = None
    owner_id: int | None = None
    my_role: Literal["owner", "admin", "member"] = "member"
    is_member: bool = True
    left_at: datetime | None = None
    member_count: int = 0
    created_at: datetime
    media_preview: list[ChatMediaItem] = Field(default_factory=list)