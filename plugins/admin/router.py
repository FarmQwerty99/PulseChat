from __future__ import annotations

from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from core.cache import SafeCache
from core.context import KernelContext
from core.database import get_db
from models import User
from plugins.admin.schemas import (
    AdminOverview,
    AuditList,
    BanRequest,
    ReportCreate,
    ReportCreated,
    ReportList,
    ReportResolution,
    ReportStatus,
    RoleUpdate,
    UserInspectResponse,
    UserList,
)
from plugins.admin.service import AdminService
from plugins.auth.dependencies import get_current_user

router = APIRouter()
reports_router = APIRouter()
REPORT_CACHE_TTL_SECONDS = 30
REPORT_STATUSES: tuple[ReportStatus, ...] = ("pending", "resolved", "dismissed")


async def _invalidate_report_cache(cache: SafeCache) -> None:
    await cache.delete_many(
        [f"admin:reports:v1:{report_status}" for report_status in REPORT_STATUSES]
    )


def _service(request: Request, session: AsyncSession) -> AdminService:
    return AdminService(request.app.state.kernel, session)


def require_permission(permission: str) -> Callable[..., User]:
    async def dependency(
        request: Request,
        user: User = Depends(get_current_user),
    ) -> User:
        kernel: KernelContext = request.app.state.kernel
        if not kernel.permissions.has_permission(
            [user.global_role],
            [],
            permission,
        ):
            raise HTTPException(
                status_code=403,
                detail="Недостаточно прав для выполнения этого действия.",
            )
        return user

    return dependency


@reports_router.post("/reports", response_model=ReportCreated, status_code=201)
async def create_report(
    payload: ReportCreate,
    request: Request,
    user: Annotated[User, Depends(require_permission("reports.create"))],
    session: AsyncSession = Depends(get_db),
) -> ReportCreated:
    report = await _service(request, session).create_report(user, payload)
    await _invalidate_report_cache(request.app.state.kernel.cache)
    return ReportCreated(
        id=report.id,
        status="pending",
        message="Жалоба отправлена модераторам.",
    )


@router.get("/overview", response_model=AdminOverview)
async def overview(
    request: Request,
    _: Annotated[User, Depends(require_permission("reports.review"))],
    session: AsyncSession = Depends(get_db),
) -> AdminOverview:
    return await _service(request, session).overview()


@router.get("/reports", response_model=ReportList)
async def list_reports(
    request: Request,
    _: Annotated[User, Depends(require_permission("reports.review"))],
    status: ReportStatus = Query(default="pending"),
    session: AsyncSession = Depends(get_db),
) -> ReportList:
    cache = request.app.state.kernel.cache
    cache_key = f"admin:reports:v1:{status}"
    cached = await cache.get(cache_key)
    if isinstance(cached, dict):
        return ReportList.model_validate(cached)

    reports, total = await _service(request, session).reports(status)
    response = ReportList(reports=reports, total=total)
    await cache.set(
        cache_key,
        response.model_dump(mode="json"),
        ttl=REPORT_CACHE_TTL_SECONDS,
    )
    return response


@router.post("/reports/{report_id}/resolve")
async def resolve_report(
    payload: ReportResolution,
    request: Request,
    report_id: int,
    user: Annotated[User, Depends(require_permission("reports.review"))],
    session: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    if payload.action == "ban_user" and not request.app.state.kernel.permissions.has_permission(
        [user.global_role],
        [],
        "users.ban",
    ):
        raise HTTPException(status_code=403, detail="Недостаточно прав для блокировки.")
    result = await _service(request, session).resolve_report(report_id, user, payload)
    await _invalidate_report_cache(request.app.state.kernel.cache)
    return result


@router.get("/users", response_model=UserList)
async def search_users(
    request: Request,
    _: Annotated[User, Depends(require_permission("users.ban"))],
    q: str | None = Query(default=None, max_length=100),
    session: AsyncSession = Depends(get_db),
) -> UserList:
    return UserList(users=await _service(request, session).users(q))


@router.post("/users/{user_id}/ban", response_model=UserList)
async def ban_user(
    payload: BanRequest,
    request: Request,
    user_id: int,
    user: Annotated[User, Depends(require_permission("users.ban"))],
    session: AsyncSession = Depends(get_db),
) -> UserList:
    updated = await _service(request, session).ban_user(
        user,
        user_id,
        payload.duration,
        payload.reason,
    )
    return UserList(users=[updated])


@router.post("/users/{user_id}/unban", response_model=UserList)
async def unban_user(
    request: Request,
    user_id: int,
    user: Annotated[User, Depends(require_permission("users.ban"))],
    session: AsyncSession = Depends(get_db),
) -> UserList:
    updated = await _service(request, session).unban_user(user, user_id)
    return UserList(users=[updated])


@router.patch("/users/{user_id}/role", response_model=UserList)
async def change_role(
    payload: RoleUpdate,
    request: Request,
    user_id: int,
    user: Annotated[User, Depends(require_permission("users.role"))],
    session: AsyncSession = Depends(get_db),
) -> UserList:
    updated = await _service(request, session).change_role(user, user_id, payload.role)
    return UserList(users=[updated])


@router.get("/audit", response_model=AuditList)
async def audit_log(
    request: Request,
    _: Annotated[User, Depends(require_permission("audit.read"))],
    limit: int = Query(default=50, ge=1, le=200),
    session: AsyncSession = Depends(get_db),
) -> AuditList:
    return AuditList(entries=await _service(request, session).audit(limit))

@router.get("/users/{user_id}/inspect", response_model=UserInspectResponse)
async def inspect_user(
    request: Request,
    user_id: int,
    _: Annotated[User, Depends(require_permission("reports.review"))],
    session: AsyncSession = Depends(get_db),
) -> UserInspectResponse:
    return await _service(request, session).inspect_user(user_id)


@router.post("/users/{user_id}/reset-avatar", response_model=UserList)
async def reset_user_avatar(
    request: Request,
    user_id: int,
    user: Annotated[User, Depends(require_permission("users.ban"))],
    session: AsyncSession = Depends(get_db),
) -> UserList:
    updated = await _service(request, session).reset_user_avatar(user, user_id)
    return UserList(users=[updated])