from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


ReportReason = Literal["spam", "abuse", "nsfw", "other"]
ReportStatus = Literal["pending", "resolved", "dismissed"]
BanDuration = Literal["24h", "7d", "permanent"]
ReportAction = Literal["dismiss", "delete_message", "ban_user"]
UserRole = Literal["user", "moderator", "admin"]


class ReportCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reported_user_id: int = Field(gt=0)
    message_id: int | None = Field(default=None, gt=0)
    reason: ReportReason
    details: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def normalize_details(self) -> ReportCreate:
        if self.details is not None:
            self.details = self.details.strip() or None
        return self


class ReportCreated(BaseModel):
    id: int
    status: ReportStatus
    message: str


class ReportResolution(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: ReportAction
    ban_duration: BanDuration | None = None
    reason: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def validate_action_details(self) -> ReportResolution:
        if self.action == "ban_user" and self.ban_duration is None:
            raise ValueError("Для бана выберите срок блокировки.")
        if self.action == "ban_user" and not (self.reason and self.reason.strip()):
            raise ValueError("Укажите причину блокировки.")
        if self.reason is not None:
            self.reason = self.reason.strip() or None
        return self


class ReportItem(BaseModel):
    id: int
    reporter_id: int
    reporter_username: str
    target_user_id: int
    target_username: str
    target_display_name: str
    chat_id: int | None
    message_id: int | None
    message_snapshot: dict[str, Any] | None
    reason: str
    details: str | None
    status: ReportStatus
    created_at: datetime


class ReportList(BaseModel):
    reports: list[ReportItem]
    total: int


class AdminOverview(BaseModel):
    total_users: int
    online_users: int
    open_reports: int
    banned_users: int


class UserAdminItem(BaseModel):
    id: int
    public_id: str
    username: str
    display_name: str
    email: str
    global_role: str
    is_banned: bool
    ban_reason: str | None
    banned_until: datetime | None


class UserList(BaseModel):
    users: list[UserAdminItem]


class BanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    duration: BanDuration
    reason: str = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def normalize_reason(self) -> BanRequest:
        self.reason = self.reason.strip()
        if not self.reason:
            raise ValueError("Укажите причину блокировки.")
        return self


class RoleUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: UserRole


class AuditItem(BaseModel):
    id: int
    actor_id: int
    actor_username: str
    action: str
    target_info: dict[str, Any]
    target_username: str | None
    created_at: datetime


class AuditList(BaseModel):
    entries: list[AuditItem]

class UserInspectResponse(BaseModel):
    user: UserAdminItem
    avatar_url: str | None = None
    bio: str | None = None
    online: bool = False
    last_seen_at: datetime
    created_at: datetime
    total_reports: int = 0
    open_reports: int = 0
    resolved_reports: int = 0
    reports: list[ReportItem] = Field(default_factory=list)
    audit_entries: list[AuditItem] = Field(default_factory=list)