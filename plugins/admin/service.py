from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.context import KernelContext
from core.logger import get_logger
from models import AuditLog, ChatMember, Message, ModerationReport, User
from plugins.admin.schemas import (
    AdminOverview,
    AuditItem,
    BanDuration,
    ReportCreate,
    ReportItem,
    ReportResolution,
    ReportStatus,
    UserAdminItem,
    UserInspectResponse,
    UserRole,
)

logger = get_logger(__name__)
ONLINE_CHECK_BATCH_SIZE = 500
ADMIN_ROLES = ("admin", "superadmin")
PROTECTED_ROLES = {"admin", "superadmin"}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _ban_expiry(duration: BanDuration) -> datetime | None:
    if duration == "permanent":
        return None
    return _utc_now() + (timedelta(hours=24) if duration == "24h" else timedelta(days=7))


def _snapshot_dict(value: str | None) -> dict[str, Any] | None:
    if value is None:
        return None
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        logger.warning("Stored report message snapshot is not valid JSON")
        return {"content": value}
    return parsed if isinstance(parsed, dict) else {"content": parsed}


def _report_item(
    report: ModerationReport,
    reporter: User,
    target: User,
) -> ReportItem:
    return ReportItem(
        id=report.id,
        reporter_id=reporter.id,
        reporter_username=reporter.username,
        target_user_id=target.id,
        target_username=target.username,
        target_display_name=target.display_name,
        chat_id=report.chat_id,
        message_id=report.message_id,
        message_snapshot=_snapshot_dict(report.message_snapshot),
        reason=report.reason,
        details=report.details,
        status=report.status,
        created_at=report.created_at,
    )


def _user_item(user: User) -> UserAdminItem:
    return UserAdminItem(
        id=user.id,
        public_id=user.public_id,
        username=user.username,
        display_name=user.display_name,
        email=user.email,
        global_role=user.global_role,
        is_banned=user.is_banned,
        ban_reason=user.ban_reason,
        banned_until=user.banned_until,
    )


class AdminService:
    def __init__(self, kernel: KernelContext, session: AsyncSession) -> None:
        self.kernel = kernel
        self.session = session

    async def create_report(
        self,
        reporter: User,
        payload: ReportCreate,
    ) -> ModerationReport:
        if payload.reported_user_id == reporter.id:
            raise HTTPException(status_code=400, detail="Нельзя пожаловаться на себя.")
        target = await self.session.get(User, payload.reported_user_id)
        if target is None:
            raise HTTPException(status_code=404, detail="Пользователь не найден.")

        message: Message | None = None
        snapshot: str | None = None
        chat_id: int | None = None
        if payload.message_id is not None:
            message = await self.session.get(Message, payload.message_id)
            if (
                message is None
                or message.sender_type == "ai"
                or message.sender_id != target.id
            ):
                raise HTTPException(
                    status_code=400,
                    detail="Выбранное сообщение не принадлежит этому пользователю.",
                )
            member = await self.session.scalar(
                select(ChatMember.id).where(
                    ChatMember.chat_id == message.chat_id,
                    ChatMember.user_id == reporter.id,
                )
            )
            if member is None:
                raise HTTPException(status_code=403, detail="Нет доступа к этому сообщению.")
            chat_id = message.chat_id
            snapshot = json.dumps(
                {
                    "content": message.content,
                    "media_url": message.media_url,
                    "message_type": message.msg_type,
                    "sender_id": message.sender_id,
                    "chat_id": message.chat_id,
                    "created_at": message.created_at.isoformat(),
                },
                ensure_ascii=False,
                separators=(",", ":"),
            )

        report = ModerationReport(
            reporter_id=reporter.id,
            target_user_id=target.id,
            chat_id=chat_id,
            message_id=message.id if message else None,
            reason=payload.reason,
            details=payload.details,
            message_snapshot=snapshot,
            status="pending",
        )
        self.session.add(report)
        await self.session.commit()
        await self.session.refresh(report)
        return report

    async def overview(self) -> AdminOverview:
        user_rows = (
            await self.session.execute(
                select(
                    User.id,
                    func.count(User.id).over().label("total_users"),
                    func.sum(case((User.is_banned.is_(True), 1), else_=0))
                    .over()
                    .label("banned_users"),
                ).order_by(User.id)
            )
        ).all()
        user_ids = [row.id for row in user_rows]
        total_users = int(user_rows[0].total_users) if user_rows else 0
        banned_users = int(user_rows[0].banned_users or 0) if user_rows else 0
        open_reports = int(
            await self.session.scalar(
                select(func.count(ModerationReport.id)).where(
                    ModerationReport.status == "pending"
                )
            )
            or 0
        )
        online_users = 0
        for offset in range(0, len(user_ids), ONLINE_CHECK_BATCH_SIZE):
            batch = user_ids[offset : offset + ONLINE_CHECK_BATCH_SIZE]
            online_users += sum(
                await self.kernel.cache.exists_many(
                    [f"online:user:{user_id}" for user_id in batch]
                )
            )
        return AdminOverview(
            total_users=total_users,
            online_users=online_users,
            open_reports=open_reports,
            banned_users=banned_users,
        )

    async def reports(self, status: ReportStatus) -> tuple[list[ReportItem], int]:
        total = int(
            await self.session.scalar(
                select(func.count(ModerationReport.id)).where(
                    ModerationReport.status == status
                )
            )
            or 0
        )
        reports = list(
            (
                await self.session.scalars(
                    select(ModerationReport)
                    .where(ModerationReport.status == status)
                    .order_by(ModerationReport.created_at.desc(), ModerationReport.id.desc())
                    .limit(200)
                )
            ).all()
        )
        user_ids = {
            user_id
            for report in reports
            for user_id in (report.reporter_id, report.target_user_id)
        }
        users = (
            {
                user.id: user
                for user in (
                    await self.session.scalars(select(User).where(User.id.in_(user_ids)))
                ).all()
            }
            if user_ids
            else {}
        )
        return (
            [
                _report_item(
                    report,
                    users[report.reporter_id],
                    users[report.target_user_id],
                )
                for report in reports
                if report.reporter_id in users and report.target_user_id in users
            ],
            total,
        )

    async def resolve_report(
        self,
        report_id: int,
        actor: User,
        payload: ReportResolution,
    ) -> dict[str, Any]:
        report = await self.session.scalar(
            select(ModerationReport)
            .where(ModerationReport.id == report_id)
            .with_for_update()
        )
        if report is None:
            raise HTTPException(status_code=404, detail="Жалоба не найдена.")
        if report.status != "pending":
            raise HTTPException(status_code=409, detail="Жалоба уже обработана.")

        target = await self.session.get(User, report.target_user_id)
        if target is None:
            raise HTTPException(status_code=404, detail="Пользователь не найден.")

        if payload.action == "ban_user":
            self._assert_can_moderate(actor, target)
            await self._assert_not_last_admin(target)
            if payload.ban_duration is None:
                raise HTTPException(status_code=422, detail="Не указан срок блокировки.")

        message: Message | None = None
        recipients: list[int] = []
        if payload.action in {"delete_message", "ban_user"} and report.message_id is not None:
            message = await self.session.get(Message, report.message_id)
            if message is not None:
                recipients = list(
                    (
                        await self.session.scalars(
                            select(ChatMember.user_id).where(
                                ChatMember.chat_id == message.chat_id
                            )
                        )
                    ).all()
                )
                self._delete_message(message)
        elif payload.action == "delete_message":
            raise HTTPException(
                status_code=409,
                detail="У этой жалобы нет сообщения для удаления.",
            )

        if payload.action == "ban_user":
            duration = payload.ban_duration
            assert duration is not None
            reason = payload.reason or "Нарушение правил сообщества"
            self._apply_ban(target, duration, reason)

        report.status = "dismissed" if payload.action == "dismiss" else "resolved"
        report.resolved_by_id = actor.id
        target_info: dict[str, Any] = {
            "report_id": report.id,
            "target_user_id": target.id,
            "target_username": target.username,
            "action": payload.action,
        }
        if payload.action == "ban_user":
            target_info.update(
                {
                    "ban_duration": payload.ban_duration,
                    "ban_reason": payload.reason,
                }
            )
        self.session.add(
            AuditLog(
                actor_id=actor.id,
                action=f"report.{payload.action}",
                target_info=target_info,
            )
        )
        await self.session.commit()

        if message is not None:
            await self.kernel.ws_manager.send_to_many(
                recipients,
                {
                    "type": "chat.message.deleted",
                    "chat_id": message.chat_id,
                    "message_id": message.id,
                    "scope": "all",
                    "content": None,
                },
            )
        if payload.action == "ban_user":
            await self.close_user_connections(target.id)
        return {"ok": True, "message": "Жалоба обработана."}

    async def users(self, query: str | None) -> list[UserAdminItem]:
        statement = select(User).order_by(User.id.desc()).limit(100)
        normalized = (query or "").strip()
        if normalized:
            if normalized.startswith("#"):
                statement = statement.where(User.public_id == normalized[1:])
            else:
                normalized = normalized.removeprefix("@").removeprefix("#")
                escaped = (
                    normalized.replace("\\", "\\\\")
                    .replace("%", "\\%")
                    .replace("_", "\\_")
                )
                pattern = f"%{escaped}%"
                statement = statement.where(
                    or_(
                        User.username.ilike(pattern, escape="\\"),
                        User.email.ilike(pattern, escape="\\"),
                        User.display_name.ilike(pattern, escape="\\"),
                        User.public_id.ilike(pattern, escape="\\"),
                    )
                )
        users = list((await self.session.scalars(statement)).all())
        return [_user_item(user) for user in users]

    async def ban_user(
        self,
        actor: User,
        user_id: int,
        duration: BanDuration,
        reason: str,
    ) -> UserAdminItem:
        target = await self._target_user(user_id)
        self._assert_can_moderate(actor, target)
        await self._assert_not_last_admin(target)
        self._apply_ban(target, duration, reason)
        self._add_audit(
            actor,
            "user.ban",
            {
                "target_user_id": target.id,
                "target_username": target.username,
                "duration": duration,
                "reason": reason,
            },
        )
        await self.session.commit()
        await self.close_user_connections(target.id)
        return _user_item(target)

    async def unban_user(self, actor: User, user_id: int) -> UserAdminItem:
        target = await self._target_user(user_id)
        self._assert_can_moderate(actor, target)
        target.is_banned = False
        target.ban_reason = None
        target.banned_until = None
        self._add_audit(
            actor,
            "user.unban",
            {"target_user_id": target.id, "target_username": target.username},
        )
        await self.session.commit()
        return _user_item(target)

    async def change_role(
        self,
        actor: User,
        user_id: int,
        role: UserRole,
    ) -> UserAdminItem:
        target = await self._target_user(user_id)
        if target.id == actor.id:
            raise HTTPException(
                status_code=400,
                detail="Нельзя изменить собственную роль.",
            )
        if target.global_role == "superadmin":
            raise HTTPException(status_code=403, detail="Роль superadmin защищена.")
        if target.global_role == "admin" and role != "admin":
            admins = int(
                await self.session.scalar(
                    select(func.count(User.id)).where(User.global_role == "admin")
                )
                or 0
            )
            if admins <= 1:
                raise HTTPException(
                    status_code=409,
                    detail="Нельзя снять роль у последнего администратора.",
                )
        previous_role = target.global_role
        target.global_role = role
        self._add_audit(
            actor,
            "user.role.change",
            {
                "target_user_id": target.id,
                "target_username": target.username,
                "previous_role": previous_role,
                "new_role": role,
            },
        )
        await self.session.commit()
        await self.kernel.ws_manager.send_to_many(
            [target.id],
            {
                "type": "user.role.updated",
                "user_id": target.id,
                "global_role": target.global_role,
            },
        )
        return _user_item(target)

    async def audit(self, limit: int) -> list[AuditItem]:
        entries = list(
            (
                await self.session.scalars(
                    select(AuditLog)
                    .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
                    .limit(limit)
                )
            ).all()
        )
        actor_ids = {entry.actor_id for entry in entries}
        target_ids = {
            target_id
            for entry in entries
            if isinstance(entry.target_info, dict)
            for target_id in [entry.target_info.get("target_user_id")]
            if isinstance(target_id, int) and not isinstance(target_id, bool)
        }
        user_ids = actor_ids | target_ids
        users = (
            {
                user.id: user
                for user in (
                    await self.session.scalars(select(User).where(User.id.in_(user_ids)))
                ).all()
            }
            if user_ids
            else {}
        )
        return [
            AuditItem(
                id=entry.id,
                actor_id=entry.actor_id,
                actor_username=users[entry.actor_id].username
                if entry.actor_id in users
                else "удалённый пользователь",
                action=entry.action,
                target_info=entry.target_info,
                target_username=(
                    users[entry.target_info["target_user_id"]].username
                    if isinstance(entry.target_info, dict)
                    and entry.target_info.get("target_user_id") in users
                    else None
                ),
                created_at=entry.created_at,
            )
            for entry in entries
        ]

    async def close_user_connections(self, user_id: int) -> None:
        sockets = tuple(self.kernel.ws_manager.active_connections.get(user_id, ()))
        for websocket in sockets:
            try:
                await websocket.close(code=1008, reason="Аккаунт заблокирован.")
            except Exception:
                logger.warning(
                    "Unable to close a banned user's WebSocket",
                    extra={"user_id": user_id},
                    exc_info=True,
                )
            finally:
                await self.kernel.ws_manager.disconnect(user_id, websocket)

    async def _target_user(self, user_id: int) -> User:
        target = await self.session.get(User, user_id)
        if target is None:
            raise HTTPException(status_code=404, detail="Пользователь не найден.")
        return target

    async def _assert_not_last_admin(self, target: User) -> None:
        if target.global_role != "admin":
            return
        admins = int(
            await self.session.scalar(
                select(func.count(User.id)).where(User.global_role == "admin")
            )
            or 0
        )
        if admins <= 1:
            raise HTTPException(
                status_code=409,
                detail="Нельзя заблокировать последнего администратора.",
            )

    @staticmethod
    def _assert_can_moderate(actor: User, target: User) -> None:
        if target.id == actor.id:
            raise HTTPException(status_code=400, detail="Нельзя заблокировать самого себя.")
        if target.global_role in PROTECTED_ROLES:
            if target.global_role == "superadmin" or actor.global_role == "moderator":
                raise HTTPException(
                    status_code=403,
                    detail="Недостаточно прав для действия над этой ролью.",
                )

    @staticmethod
    def _apply_ban(target: User, duration: BanDuration, reason: str) -> None:
        target.is_banned = True
        target.ban_reason = reason[:500]
        target.banned_until = _ban_expiry(duration)

    @staticmethod
    def _delete_message(message: Message) -> None:
        message.is_deleted_for_all = True
        message.content = None
        message.media_url = None
        message.media_meta = None

    def _add_audit(
        self,
        actor: User,
        action: str,
        target_info: dict[str, Any],
    ) -> None:
        self.session.add(
            AuditLog(actor_id=actor.id, action=action, target_info=target_info)
        )

    async def inspect_user(self, user_id: int) -> UserInspectResponse:
        target = await self._target_user(user_id)
        online = await self.kernel.cache.exists(f"online:user:{target.id}")

        raw_reports = list(
            (
                await self.session.scalars(
                    select(ModerationReport)
                    .where(ModerationReport.target_user_id == target.id)
                    .order_by(ModerationReport.created_at.desc(), ModerationReport.id.desc())
                    .limit(50)
                )
            ).all()
        )
        reporter_ids = {r.reporter_id for r in raw_reports}
        reporters = (
            {
                u.id: u
                for u in (
                    await self.session.scalars(select(User).where(User.id.in_(reporter_ids)))
                ).all()
            }
            if reporter_ids
            else {}
        )
        report_items = [
            _report_item(r, reporters[r.reporter_id], target)
            for r in raw_reports
            if r.reporter_id in reporters
        ]

        total_reports = int(
            await self.session.scalar(
                select(func.count(ModerationReport.id)).where(
                    ModerationReport.target_user_id == target.id
                )
            )
            or 0
        )
        open_reports = int(
            await self.session.scalar(
                select(func.count(ModerationReport.id)).where(
                    ModerationReport.target_user_id == target.id,
                    ModerationReport.status == "pending",
                )
            )
            or 0
        )
        resolved_reports = int(
            await self.session.scalar(
                select(func.count(ModerationReport.id)).where(
                    ModerationReport.target_user_id == target.id,
                    ModerationReport.status == "resolved",
                )
            )
            or 0
        )

        recent_audit = await self.audit(100)
        user_audit = [
            entry
            for entry in recent_audit
            if isinstance(entry.target_info, dict)
            and entry.target_info.get("target_user_id") == target.id
        ][:30]

        return UserInspectResponse(
            user=_user_item(target),
            avatar_url=target.avatar_url,
            bio=target.bio,
            online=online,
            last_seen_at=target.last_seen_at,
            created_at=target.created_at,
            total_reports=total_reports,
            open_reports=open_reports,
            resolved_reports=resolved_reports,
            reports=report_items,
            audit_entries=user_audit,
        )

    async def reset_user_avatar(self, actor: User, user_id: int) -> UserAdminItem:
        target = await self._target_user(user_id)
        self._assert_can_moderate(actor, target)
        target.avatar_url = None
        self._add_audit(
            actor,
            "user.avatar.reset",
            {"target_user_id": target.id, "target_username": target.username},
        )
        await self.session.commit()
        await self.kernel.ws_manager.send_to_many(
            [target.id],
            {
                "type": "user.profile.updated",
                "user": {
                    "id": target.id,
                    "display_name": target.display_name,
                    "username": target.username,
                    "avatar_url": None,
                },
            },
        )
        return _user_item(target)

def _admin_email() -> str | None:
    configured = os.getenv("ADMIN_EMAIL")
    if configured and configured.strip():
        return configured.strip().strip("\"'").lower()

    env_file = Path(__file__).resolve().parents[2] / ".env"
    if not env_file.is_file():
        return None
    try:
        for line in env_file.read_text(encoding="utf-8").splitlines():
            key, separator, value = line.partition("=")
            if separator and key.strip().removeprefix("export ").strip() == "ADMIN_EMAIL":
                value = value.split(" #", 1)[0].strip().strip("\"'")
                return value.lower() or None
    except (OSError, UnicodeError):
        logger.warning("Unable to read ADMIN_EMAIL from the project .env file", exc_info=True)
    return None


async def ensure_initial_admin(kernel: KernelContext) -> None:
    async with kernel.db_session_factory() as session:
        existing = await session.scalar(
            select(User.id).where(User.global_role.in_(ADMIN_ROLES)).limit(1)
        )
        if existing is not None:
            return
        email = _admin_email()
        if email:
            candidate = await session.scalar(
                select(User).where(func.lower(User.email) == email).limit(1)
            )
        else:
            candidate = await session.get(User, 1)
        if candidate is None or candidate.global_role == "superadmin":
            return
        candidate.global_role = "admin"
        await session.commit()
        logger.info(
            "Initial administrator role assigned",
            extra={"module_context": "admin", "user_id": candidate.id},
        )


async def expire_bans(kernel: KernelContext) -> None:
    async with kernel.db_session_factory() as session:
        expired_users = list(
            (
                await session.scalars(
                    select(User).where(
                        User.is_banned.is_(True),
                        User.banned_until.is_not(None),
                        User.banned_until <= _utc_now(),
                    )
                )
            ).all()
        )
        for user in expired_users:
            user.is_banned = False
            user.ban_reason = None
            user.banned_until = None
        await session.commit()


async def maintain_admin_state(kernel: KernelContext) -> None:
    await ensure_initial_admin(kernel)
    await expire_bans(kernel)
