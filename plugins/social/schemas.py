from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

RelationshipStatus = Literal[
    "none",
    "friends",
    "outgoing_request",
    "incoming_request",
    "blocked_by_me",
    "blocked_me",
]


class SocialUser(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    public_id: str
    username: str
    display_name: str
    avatar_url: str | None
    bio: str | None
    is_online: bool
    last_seen_at: datetime
    relationship: RelationshipStatus


class FriendRequestItem(BaseModel):
    request_id: int
    user: SocialUser
    created_at: datetime


class FriendsResponse(BaseModel):
    friends: list[SocialUser] = Field(default_factory=list)
    incoming: list[FriendRequestItem] = Field(default_factory=list)
    outgoing: list[FriendRequestItem] = Field(default_factory=list)


class BlockedUsersResponse(BaseModel):
    blocked: list[SocialUser] = Field(default_factory=list)


class FriendRequestCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_user_id: int = Field(gt=0)


class FriendRequestRespond(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: int = Field(gt=0)
    action: Literal["accept", "decline"]


class SocialMutationResponse(BaseModel):
    ok: bool = True
    message: str
    request_id: int | None = None
