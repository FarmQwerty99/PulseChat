from __future__ import annotations

import asyncio
import time
from pathlib import Path, PurePosixPath
from typing import BinaryIO
from urllib.parse import quote

from supabase import Client, create_client

from core.config import Settings, settings
from core.logger import get_logger

logger = get_logger(__name__)
MEDIA_DIRECTORY = Path(__file__).resolve().parents[1] / "local_media"
STORAGE_BUCKET = "pulse-media"


class StorageService:
    def __init__(
        self,
        app_settings: Settings = settings,
        media_directory: Path = MEDIA_DIRECTORY,
        client: Client | None = None,
    ) -> None:
        self._settings = app_settings
        self.media_directory = media_directory.resolve()
        supabase_url = (app_settings.supabase_url or "").strip()
        supabase_key = (
            app_settings.supabase_key.get_secret_value().strip()
            if app_settings.supabase_key is not None
            else ""
        )
        self._has_credentials = bool(supabase_url and supabase_key)
        self._client = client
        self._client_error: str | None = None
        if self._has_credentials and self._client is None:
            try:
                supabase_key = app_settings.supabase_key
                supabase_url = app_settings.supabase_url
                if supabase_key is None or supabase_url is None:
                    raise RuntimeError("Supabase URL and key must both be configured")
                self._client = create_client(
                    supabase_url,
                    supabase_key.get_secret_value(),
                )
            except Exception as exc:
                self._client_error = str(exc)[:300] or exc.__class__.__name__
                logger.exception("Supabase Storage client initialization failed")

    @property
    def uses_local_fallback(self) -> bool:
        return not self._has_credentials and self._settings.env == "local"

    @property
    def initial_status(self) -> str:
        if self._has_credentials:
            return "configured" if self._client is not None else "error"
        return "local_fallback" if self.uses_local_fallback else "error"

    async def start(self) -> None:
        if self.uses_local_fallback:
            await asyncio.to_thread(self.media_directory.mkdir, parents=True, exist_ok=True)

    async def upload_file(
        self,
        file_path: str,
        content: bytes | bytearray | BinaryIO,
        content_type: str = "application/octet-stream",
    ) -> str:
        object_key = self._normalize_key(file_path)
        data = await asyncio.to_thread(self._read_content, content)
        if self._has_credentials:
            client = self._require_client()

            def upload() -> str:
                bucket = client.storage.from_(STORAGE_BUCKET)
                bucket.upload(
                    object_key,
                    data,
                    file_options={"content-type": content_type, "upsert": "true"},
                )
                return str(bucket.get_public_url(object_key))

            try:
                return await asyncio.to_thread(upload)
            except Exception:
                logger.exception("Supabase Storage upload failed")
                raise
        self._require_local_fallback()
        destination = self._local_path(object_key)
        await asyncio.to_thread(destination.parent.mkdir, parents=True, exist_ok=True)
        await asyncio.to_thread(destination.write_bytes, data)
        return f"/media/{quote(object_key, safe='/')}"

    async def delete_file(self, file_path: str) -> bool:
        object_key = self._normalize_key(file_path)
        if self._has_credentials:
            client = self._require_client()
            try:
                await asyncio.to_thread(
                    client.storage.from_(STORAGE_BUCKET).remove,
                    [object_key],
                )
                return True
            except Exception:
                logger.exception("Supabase Storage delete failed")
                raise
        self._require_local_fallback()
        destination = self._local_path(object_key)
        try:
            await asyncio.to_thread(destination.unlink)
            return True
        except FileNotFoundError:
            return False

    async def ping_storage(self) -> dict[str, str | float]:
        started_at = time.perf_counter()
        if not self._has_credentials:
            if self.uses_local_fallback:
                await self.start()
                return {
                    "status": "local_fallback",
                    "backend": "local",
                    "latency_ms": round((time.perf_counter() - started_at) * 1000, 2),
                }
            return {
                "status": "error",
                "backend": "unconfigured",
                "latency_ms": round((time.perf_counter() - started_at) * 1000, 2),
            }
        try:
            client = self._require_client()
            await asyncio.wait_for(
                asyncio.to_thread(client.storage.list_buckets),
                timeout=6.0,
            )
            return {
                "status": "awake",
                "backend": "supabase",
                "latency_ms": round((time.perf_counter() - started_at) * 1000, 2),
            }
        except Exception as exc:
            logger.warning(
                "Supabase Storage ping failed: %s",
                str(exc)[:300] or exc.__class__.__name__,
                extra={"module_context": "storage"},
            )
            return {
                "status": "error",
                "backend": "supabase",
                "latency_ms": round((time.perf_counter() - started_at) * 1000, 2),
            }

    def _require_client(self) -> Client:
        if self._client is None:
            raise RuntimeError(
                self._client_error or "Supabase Storage client is not configured"
            )
        return self._client

    def _require_local_fallback(self) -> None:
        if not self.uses_local_fallback:
            raise RuntimeError(
                "Storage is not configured; local media fallback is available only in ENV=local"
            )

    def _local_path(self, object_key: str) -> Path:
        destination = (self.media_directory / object_key).resolve()
        if not destination.is_relative_to(self.media_directory):
            raise ValueError("Storage object path escapes the local media directory")
        return destination

    @staticmethod
    def _normalize_key(self, file_path: str) -> str:
        if not file_path or "\\" in file_path:
            raise ValueError("Storage object path must be a non-empty POSIX path")
        path = PurePosixPath(file_path)
        if (
            path.is_absolute()
            or file_path.endswith("/")
            or any(part in {"", ".", ".."} for part in path.parts)
        ):
            raise ValueError("Storage object path must not be absolute or traverse directories")
        clean_path = path.as_posix()
        env_prefix = f"{self._settings.env}/"
        if not clean_path.startswith(env_prefix):
            return f"{env_prefix}{clean_path}"
        return clean_path

    @staticmethod
    def _read_content(content: bytes | bytearray | BinaryIO) -> bytes:
        if isinstance(content, bytes):
            return content
        if isinstance(content, bytearray):
            return bytes(content)
        data = content.read()
        if not isinstance(data, bytes):
            raise TypeError("Storage upload content must be binary")
        return data
