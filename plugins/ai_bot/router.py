from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from core.context import KernelContext
from models import User
from plugins.auth.dependencies import get_current_user
from plugins.ai_bot.service import clear_personal_history

router = APIRouter()


@router.post("/clear-history")
async def clear_ai_history(
    request: Request,
    user: User = Depends(get_current_user),
) -> dict[str, bool | str]:
    kernel: KernelContext = request.app.state.kernel
    cleared = await clear_personal_history(kernel, user.id)
    if not cleared:
        raise HTTPException(status_code=404, detail="Персональный чат не найден.")
    return {"ok": True, "message": "История ИИ-чата очищена."}
