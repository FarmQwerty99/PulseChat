from __future__ import annotations

import asyncio
import json
import math
import threading
import time
from typing import Any

from core.logger import get_logger
from core.performance import record_redis_operation

logger = get_logger(__name__)


def _validate_ttl(ttl: float | None) -> None:
    if ttl is not None and not math.isfinite(ttl):
        raise ValueError("Cache TTL must be a finite number of seconds")


class InMemoryCache:
    def __init__(self, cleanup_interval: float = 30.0) -> None:
        self._values: dict[str, tuple[Any, float | None]] = {}
        self._lock = threading.RLock()
        self._cleanup_interval = cleanup_interval
        self._cleanup_task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        if self._cleanup_task is None or self._cleanup_task.done():
            self._cleanup_task = asyncio.create_task(self._cleanup_loop())

    async def close(self) -> None:
        task, self._cleanup_task = self._cleanup_task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def get(self, key: str) -> Any | None:
        with self._lock:
            item = self._values.get(key)
            if item is None:
                return None
            value, expires_at = item
            if expires_at is not None and expires_at <= time.monotonic():
                self._values.pop(key, None)
                return None
            return value

    async def set(self, key: str, value: Any, ttl: float | None = None) -> None:
        _validate_ttl(ttl)
        expires_at = None if ttl is None else time.monotonic() + max(ttl, 0)
        with self._lock:
            self._values[key] = (value, expires_at)

    async def set_if_absent(
        self,
        key: str,
        value: Any,
        ttl: float | None = None,
    ) -> bool:
        _validate_ttl(ttl)
        if ttl is not None and ttl <= 0:
            return False
        with self._lock:
            item = self._values.get(key)
            if item is not None:
                _, expires_at = item
                if expires_at is None or expires_at > time.monotonic():
                    return False
                self._values.pop(key, None)
            expires_at = None if ttl is None else time.monotonic() + ttl
            self._values[key] = (value, expires_at)
            return True

    async def delete(self, key: str) -> bool:
        with self._lock:
            if key not in self._values:
                return False
            self._values.pop(key)
            return True

    async def delete_many(self, keys: list[str]) -> int:
        return sum(await asyncio.gather(*(self.delete(key) for key in keys)))

    async def exists(self, key: str) -> bool:
        with self._lock:
            item = self._values.get(key)
            if item is None:
                return False
            _, expires_at = item
            if expires_at is not None and expires_at <= time.monotonic():
                self._values.pop(key, None)
                return False
            return True

    async def exists_many(self, keys: list[str]) -> list[bool]:
        return [await self.exists(key) for key in keys]

    async def _cleanup_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(self._cleanup_interval)
                now = time.monotonic()
                with self._lock:
                    expired = [
                        key
                        for key, (_, expires_at) in self._values.items()
                        if expires_at is not None and expires_at <= now
                    ]
                    for key in expired:
                        self._values.pop(key, None)
        except asyncio.CancelledError:
            raise


class SafeCache:
    def __init__(self, redis_url: str | None, namespace: str = "local") -> None:
        self._redis_url = redis_url
        clean_namespace = (namespace or "local").strip().strip(":")
        self._prefix = f"{clean_namespace}:" if clean_namespace else ""
        self._redis: Any | None = None
        self._redis_lock = asyncio.Lock()
        self._memory = InMemoryCache()
        self.is_redis_active = False

    def _k(self, key: str) -> str:
        if not self._prefix or key.startswith(self._prefix):
            return key
        return f"{self._prefix}{key}"

    async def start(self) -> None:
        await self._memory.start()
        if not self._redis_url:
            logger.info("REDIS_URL not configured; using in-memory cache")
            return
        client: Any | None = None
        try:
            from redis.asyncio import Redis

            client = Redis.from_url(
                self._redis_url,
                decode_responses=True,
                socket_connect_timeout=2.0,
                socket_timeout=2.0,
            )
            await client.ping()
            self._redis = client
            self.is_redis_active = True
            logger.info("Redis cache connected (namespace=%s)", self._prefix.rstrip(":"))
        except Exception:
            logger.exception("Redis unavailable; using in-memory cache")
            if client is not None:
                try:
                    await client.aclose()
                except Exception:
                    logger.exception("Failed to close Redis client after startup failure")
            await self._deactivate_redis()

    async def close(self) -> None:
        await self._deactivate_redis()
        await self._memory.close()

    async def get(self, key: str) -> Any | None:
        scoped_key = self._k(key)
        if not self.is_redis_active or self._redis is None:
            return await self._memory.get(scoped_key)
        started_at = time.perf_counter()
        try:
            raw = await self._redis.get(scoped_key)
            return None if raw is None else json.loads(raw)
        except Exception:
            await self._fallback("get")
            return await self._memory.get(scoped_key)
        finally:
            record_redis_operation(time.perf_counter() - started_at)

    async def mget(self, keys: list[str]) -> list[Any | None]:
        if not keys:
            return []
        scoped_keys = [self._k(key) for key in keys]
        if not self.is_redis_active or self._redis is None:
            return await asyncio.gather(*(self._memory.get(key) for key in scoped_keys))

        started_at = time.perf_counter()
        try:
            pipeline = self._redis.pipeline(transaction=False)
            pipeline.mget(scoped_keys)
            values = (await pipeline.execute())[0]
            return [None if value is None else json.loads(value) for value in values]
        except Exception:
            await self._fallback("mget")
            return await asyncio.gather(*(self._memory.get(key) for key in scoped_keys))
        finally:
            record_redis_operation(time.perf_counter() - started_at)

    async def set(self, key: str, value: Any, ttl: float | None = None) -> None:
        _validate_ttl(ttl)
        scoped_key = self._k(key)
        try:
            encoded = json.dumps(
                value,
                separators=(",", ":"),
                ensure_ascii=False,
                default=str,
            )
        except (TypeError, ValueError):
            logger.exception("Cache value serialization failed", extra={"cache_key": scoped_key})
            raise
        if not self.is_redis_active or self._redis is None:
            await self._memory.set(scoped_key, value, ttl)
            return
        started_at = time.perf_counter()
        try:
            if ttl is None:
                await self._redis.set(scoped_key, encoded)
            elif ttl <= 0:
                await self._redis.delete(scoped_key)
            else:
                await self._redis.set(scoped_key, encoded, px=max(1, int(ttl * 1000)))
        except Exception:
            await self._fallback("set")
            await self._memory.set(scoped_key, value, ttl)
        finally:
            record_redis_operation(time.perf_counter() - started_at)

    async def set_if_absent(
        self,
        key: str,
        value: Any,
        ttl: float | None = None,
    ) -> bool:
        _validate_ttl(ttl)
        if ttl is not None and ttl <= 0:
            return False
        scoped_key = self._k(key)
        try:
            encoded = json.dumps(
                value,
                separators=(",", ":"),
                ensure_ascii=False,
                default=str,
            )
        except (TypeError, ValueError):
            logger.exception("Cache value serialization failed", extra={"cache_key": scoped_key})
            raise
        if not self.is_redis_active or self._redis is None:
            return await self._memory.set_if_absent(scoped_key, value, ttl)

        started_at = time.perf_counter()
        try:
            options: dict[str, Any] = {"nx": True}
            if ttl is not None:
                options["px"] = max(1, int(ttl * 1000))
            return await self._redis.set(scoped_key, encoded, **options) is not None
        except Exception:
            await self._fallback("set_if_absent")
            return await self._memory.set_if_absent(scoped_key, value, ttl)
        finally:
            record_redis_operation(time.perf_counter() - started_at)

    async def delete(self, key: str) -> bool:
        scoped_key = self._k(key)
        if not self.is_redis_active or self._redis is None:
            return await self._memory.delete(scoped_key)
        started_at = time.perf_counter()
        try:
            return bool(await self._redis.delete(scoped_key))
        except Exception:
            await self._fallback("delete")
            return await self._memory.delete(scoped_key)
        finally:
            record_redis_operation(time.perf_counter() - started_at)

    async def delete_many(self, keys: list[str]) -> int:
        if not keys:
            return 0
        scoped_keys = [self._k(key) for key in keys]
        if not self.is_redis_active or self._redis is None:
            return await self._memory.delete_many(scoped_keys)
        started_at = time.perf_counter()
        try:
            pipeline = self._redis.pipeline(transaction=False)
            for key in scoped_keys:
                pipeline.delete(key)
            return sum(int(result) for result in await pipeline.execute())
        except Exception:
            await self._fallback("delete_many")
            return await self._memory.delete_many(scoped_keys)
        finally:
            record_redis_operation(time.perf_counter() - started_at)

    async def exists(self, key: str) -> bool:
        scoped_key = self._k(key)
        if not self.is_redis_active or self._redis is None:
            return await self._memory.exists(scoped_key)
        started_at = time.perf_counter()
        try:
            return bool(await self._redis.exists(scoped_key))
        except Exception:
            await self._fallback("exists")
            return await self._memory.exists(scoped_key)
        finally:
            record_redis_operation(time.perf_counter() - started_at)

    async def exists_many(self, keys: list[str]) -> list[bool]:
        if not keys:
            return []
        scoped_keys = [self._k(key) for key in keys]
        if not self.is_redis_active or self._redis is None:
            return await asyncio.gather(*(self._memory.exists(key) for key in scoped_keys))

        started_at = time.perf_counter()
        try:
            pipeline = self._redis.pipeline(transaction=False)
            for key in scoped_keys:
                pipeline.exists(key)
            return [bool(value) for value in await pipeline.execute()]
        except Exception:
            await self._fallback("exists_many")
            return await asyncio.gather(*(self._memory.exists(key) for key in scoped_keys))
        finally:
            record_redis_operation(time.perf_counter() - started_at)

    async def ping(self) -> dict[str, Any]:
        if not self.is_redis_active or self._redis is None:
            return {"status": "memory", "active": False}
        started_at = time.perf_counter()
        try:
            await self._redis.ping()
            latency_ms = round((time.perf_counter() - started_at) * 1000, 2)
            return {"status": "awake", "active": True, "latency_ms": latency_ms}
        except Exception:
            await self._fallback("ping")
            return {"status": "error", "active": False}
        finally:
            record_redis_operation(time.perf_counter() - started_at)

    async def _deactivate_redis(self) -> None:
        async with self._redis_lock:
            client, self._redis = self._redis, None
            self.is_redis_active = False
        if client is not None:
            try:
                await client.aclose()
            except Exception:
                logger.exception("Failed to close Redis client")

    async def _fallback(self, operation: str) -> None:
        logger.warning("Redis operation '%s' failed; switching to in-memory cache", operation)
        await self._deactivate_redis()