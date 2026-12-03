from __future__ import annotations

import threading
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PermissionInfo:
    perm_key: str
    description: str
    plugin_name: str
    default_roles: tuple[str, ...]


class PermissionRegistry:
    def __init__(self) -> None:
        self._permissions: dict[str, PermissionInfo] = {}
        self._lock = threading.RLock()

    def register_permission(
        self,
        perm_key: str,
        description: str,
        plugin_name: str,
        default_roles: list[str] | None = None,
    ) -> None:
        if not perm_key.strip():
            raise ValueError("Permission key must not be empty")
        roles = tuple(
            dict.fromkeys(["superadmin"] if default_roles is None else default_roles)
        )
        permission = PermissionInfo(
            perm_key=perm_key,
            description=description,
            plugin_name=plugin_name,
            default_roles=roles,
        )
        with self._lock:
            existing = self._permissions.get(perm_key)
            if existing is not None and existing != permission:
                raise ValueError(f"Permission {perm_key!r} is already registered")
            self._permissions[perm_key] = permission

    def has_permission(
        self,
        user_roles: list[str],
        user_custom_perms: list[str],
        perm_key: str,
    ) -> bool:
        if "superadmin" in user_roles or perm_key in user_custom_perms:
            return True
        with self._lock:
            permission = self._permissions.get(perm_key)
            if permission is None:
                return False
            return bool(set(user_roles).intersection(permission.default_roles))

    def get_all_permissions(self) -> dict[str, dict[str, str | list[str]]]:
        with self._lock:
            return {
                key: {
                    "perm_key": item.perm_key,
                    "description": item.description,
                    "plugin_name": item.plugin_name,
                    "default_roles": list(item.default_roles),
                }
                for key, item in self._permissions.items()
            }
