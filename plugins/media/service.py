from __future__ import annotations

import base64
import logging
import uuid

from fastapi import HTTPException, UploadFile

from core.context import KernelContext

logger = logging.getLogger(__name__)

MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_VIDEO_BYTES = 30 * 1024 * 1024
MAX_VOICE_BYTES = 10 * 1024 * 1024

FILE_TYPES: dict[str, dict[str, tuple[int, str]]] = {
    "image": {
        "image/jpeg": (MAX_IMAGE_BYTES, ".jpg"),
        "image/png": (MAX_IMAGE_BYTES, ".png"),
        "image/webp": (MAX_IMAGE_BYTES, ".webp"),
        "image/gif": (MAX_IMAGE_BYTES, ".gif"),
    },
    "video": {
        "video/mp4": (MAX_VIDEO_BYTES, ".mp4"),
        "video/webm": (MAX_VIDEO_BYTES, ".webm"),
    },
    "voice": {
        "audio/webm": (MAX_VOICE_BYTES, ".weba"),
        "audio/ogg": (MAX_VOICE_BYTES, ".ogg"),
        "audio/mp4": (MAX_VOICE_BYTES, ".m4a"),
        "audio/mpeg": (MAX_VOICE_BYTES, ".mp3"),
    },
}

STICKER_DEFINITIONS = (
    ("hello", "👋", "#5a65c8", "#23294d", "Привет"),
    ("like", "👍", "#458fd4", "#1b3750", "Лайк"),
    ("laugh", "😂", "#e7a847", "#563b1c", "Смех"),
    ("fire", "🔥", "#e76849", "#54251f", "Огонь"),
    ("shock", "😮", "#9d70dc", "#392750", "Шок"),
    ("sad", "😢", "#648bc4", "#263854", "Грусть"),
    ("heart", "💜", "#c15eb3", "#4b244b", "Сердечко"),
    ("cool", "😎", "#38a99b", "#17423e", "Круто"),
    ("thinking", "🤔", "#a4875a", "#473923", "Думает"),
    ("victory", "✌️", "#58ae74", "#21482e", "Победа"),
    ("coffee", "☕", "#ba805b", "#4d3025", "Кофе"),
    ("byte", "🤖", "#5b9cba", "#203e4a", "Байт"),
)


def _matches_signature(content_type: str, data: bytes) -> bool:
    if content_type == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff")
    if content_type == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if content_type == "image/gif":
        return data.startswith((b"GIF87a", b"GIF89a"))
    if content_type == "image/webp":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    if content_type in {"video/webm", "audio/webm"}:
        return data.startswith(b"\x1a\x45\xdf\xa3")
    if content_type == "audio/ogg":
        return data.startswith(b"OggS")
    if content_type in {"video/mp4", "audio/mp4"}:
        return len(data) >= 8 and data[4:8] == b"ftyp"
    if content_type == "audio/mpeg":
        return data.startswith(b"ID3") or (
            len(data) >= 2 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0
        )
    return False


async def upload_media(
    kernel: KernelContext,
    user_id: int,
    upload: UploadFile,
    kind: str,
) -> dict[str, str | int]:
    allowed_types = FILE_TYPES.get(kind)
    if allowed_types is None:
        raise HTTPException(status_code=400, detail="Неизвестный тип медиафайла.")

    content_type = (upload.content_type or "").split(";", maxsplit=1)[0].strip().lower()
    file_type = allowed_types.get(content_type)
    if file_type is None:
        raise HTTPException(
            status_code=400,
            detail="Формат файла не поддерживается для этого типа медиа.",
        )
    max_bytes, extension = file_type

    content = bytearray()
    while chunk := await upload.read(1024 * 1024):
        content.extend(chunk)
        if len(content) > max_bytes:
            raise HTTPException(
                status_code=400,
                detail=f"Размер файла превышает допустимый лимит ({max_bytes // (1024 * 1024)} МБ).",
            )

    if not content:
        raise HTTPException(status_code=400, detail="Файл пуст.")
    data = bytes(content)
    if not _matches_signature(content_type, data):
        raise HTTPException(
            status_code=400,
            detail="Содержимое файла не соответствует указанному формату.",
        )

    file_name = f"{uuid.uuid4().hex}{extension}"
    object_key = f"chat_media/{user_id}/{file_name}"
    try:
        media_url = await kernel.storage.upload_file(object_key, data, content_type)
    except Exception as exc:
        logger.exception(
            "Media upload failed",
            extra={"module_context": "media", "user_id": user_id},
        )
        raise HTTPException(
            status_code=503,
            detail="Не удалось сохранить файл. Попробуйте позже.",
        ) from exc

    return {
        "media_url": media_url,
        "message_type": kind,
        "file_name": file_name,
        "size": len(data),
    }


def get_stickers() -> list[dict[str, str]]:
    stickers: list[dict[str, str]] = []
    for sticker_id, emoji, accent, background, title in STICKER_DEFINITIONS:
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="140" height="140" '
            'viewBox="0 0 140 140">'
            f'<rect width="140" height="140" rx="34" fill="{background}"/>'
            f'<circle cx="70" cy="70" r="52" fill="{accent}" opacity=".28"/>'
            f'<text x="70" y="91" text-anchor="middle" font-size="66">{emoji}</text>'
            "</svg>"
        )
        encoded_svg = base64.b64encode(svg.encode("utf-8")).decode("ascii")
        stickers.append(
            {
                "id": sticker_id,
                "pack_name": "Pulse Reactions",
                "emoji": emoji,
                "title": title,
                "url": f"data:image/svg+xml;base64,{encoded_svg}",
            }
        )
    return stickers
