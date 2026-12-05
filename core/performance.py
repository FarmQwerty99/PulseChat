from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass


@dataclass(slots=True)
class RequestPerformance:
    query_count: int = 0
    database_seconds: float = 0.0
    redis_seconds: float = 0.0


request_performance: ContextVar[RequestPerformance | None] = ContextVar(
    "pulsechat_request_performance",
    default=None,
)


def record_database_query(elapsed_seconds: float) -> None:
    metrics = request_performance.get()
    if metrics is not None:
        metrics.query_count += 1
        metrics.database_seconds += elapsed_seconds


def record_redis_operation(elapsed_seconds: float) -> None:
    metrics = request_performance.get()
    if metrics is not None:
        metrics.redis_seconds += elapsed_seconds
