from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile

from core.context import KernelContext
from models import User
from plugins.auth.dependencies import get_current_user
from plugins.media.service import get_stickers, upload_media

router = APIRouter()


@router.post("/upload")
async def upload(
    request: Request,
    file: UploadFile = File(...),
    kind: str = Form(...),
    user: User = Depends(get_current_user),
) -> dict[str, str | int]:
    kernel: KernelContext = request.app.state.kernel
    try:
        return await upload_media(kernel, user.id, file, kind)
    finally:
        await file.close()


@router.get("/stickers")
async def stickers() -> dict[str, list[dict[str, str]]]:
    return {"stickers": get_stickers()}
