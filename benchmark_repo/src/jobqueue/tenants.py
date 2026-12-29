from __future__ import annotations

from .models import TenantConfig


class TenantRegistry:
    def __init__(self, tenants: dict[str, TenantConfig] | None = None) -> None:
        self._tenants: dict[str, TenantConfig] = dict(tenants or {})

    def register(self, config: TenantConfig) -> None:
        self._tenants[config.tenant_id] = config

    def get(self, tenant_id: str) -> TenantConfig | None:
        cfg = self._tenants.get(tenant_id)
        if cfg is None or not cfg.active:
            return None
        return cfg

    def list_ids(self) -> list[str]:
        return sorted(self._tenants.keys())
