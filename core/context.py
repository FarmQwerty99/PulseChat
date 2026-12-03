from __future__ import annotations

from dataclasses import dataclass

from core.cache import SafeCache
from core.config import Settings
from core.event_bus import EventBus
from core.hooks import HookPipeline
from core.permissions import PermissionRegistry
from core.registry import PluginRegistry
from core.scheduler import KernelScheduler
from core.ws_manager import ConnectionManager


@dataclass(slots=True)
class KernelContext:
    event_bus: EventBus
    hooks: HookPipeline
    cache: SafeCache
    ws_manager: ConnectionManager
    registry: PluginRegistry
    scheduler: KernelScheduler
    permissions: PermissionRegistry
    settings: Settings
