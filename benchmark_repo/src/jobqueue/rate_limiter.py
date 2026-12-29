from __future__ import annotations

import time


class TenantRateLimiter:
    """Per-tenant request rate limiter."""

    def __init__(self) -> None:
        self._counts: dict[str, int] = {}

    def allow(
        self,
        tenant_id: str,
        limit: int,
        window_seconds: float,
        *,
        now: float | None = None,
    ) -> bool:
        if limit <= 0:
            return False
        count = self._counts.get(tenant_id, 0)
        if count >= limit:
            return False
        self._counts[tenant_id] = count + 1
        return True

    def remaining(
        self,
        tenant_id: str,
        limit: int,
        window_seconds: float,
        *,
        now: float | None = None,
    ) -> int:
        used = self._counts.get(tenant_id, 0)
        return max(0, limit - used)
