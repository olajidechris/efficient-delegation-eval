from __future__ import annotations

import json
import time
import uuid
from typing import Any

from .auth import verify_webhook_signature
from .metrics import MetricsCollector
from .models import Job
from .queue_store import QueueStore
from .rate_limiter import TenantRateLimiter
from .tenants import TenantRegistry


class PermissionError_(PermissionError):
    """Raised when authentication or tenant authorization fails."""


class RateLimitError(RuntimeError):
    """Raised when a tenant exceeds its rate limit."""


class JobQueueAPI:
    def __init__(
        self,
        tenants: TenantRegistry,
        store: QueueStore,
        rate_limiter: TenantRateLimiter,
        metrics: MetricsCollector | None = None,
    ) -> None:
        self._tenants = tenants
        self._store = store
        self._rate_limiter = rate_limiter
        self._metrics = metrics or MetricsCollector()

    def submit_webhook_job(
        self,
        tenant_id: str,
        raw_body: bytes,
        *,
        timestamp: str | None,
        signature: str | None,
        now: float | None = None,
    ) -> Job:
        tenant = self._tenants.get(tenant_id)
        if tenant is None:
            raise PermissionError_(f"Unknown or inactive tenant: {tenant_id}")
        if not verify_webhook_signature(
            tenant.signing_secret, timestamp, signature, raw_body, now=now
        ):
            self._metrics.increment("auth_rejected", tenant_id)
            raise PermissionError_("Invalid webhook signature")
        if not self._rate_limiter.allow(
            tenant_id,
            tenant.rate_limit_per_window,
            tenant.window_seconds,
            now=now,
        ):
            self._metrics.increment("rate_limited", tenant_id)
            raise RateLimitError(f"Rate limit exceeded for tenant {tenant_id}")

        data = json.loads(raw_body.decode("utf-8"))
        job = Job(
            job_id=data.get("job_id") or f"job_{uuid.uuid4().hex[:12]}",
            tenant_id=tenant_id,
            webhook_url=data["webhook_url"],
            payload=data.get("payload", {}),
            idempotency_key=data.get("idempotency_key"),
            max_retries=int(data.get("max_retries", 3)),
            created_at=time.time() if now is None else now,
            updated_at=time.time() if now is None else now,
        )
        stored = self._store.enqueue(job)
        self._metrics.increment("jobs_enqueued", tenant_id)
        return stored

    def get_job(self, tenant_id: str, job_id: str) -> Job | None:
        if self._tenants.get(tenant_id) is None:
            raise PermissionError_(f"Unknown or inactive tenant: {tenant_id}")
        return self._store.get(job_id)

    def cancel_job(self, tenant_id: str, job_id: str, *, now: float | None = None) -> bool:
        if self._tenants.get(tenant_id) is None:
            raise PermissionError_(f"Unknown or inactive tenant: {tenant_id}")
        ok = self._store.cancel(job_id, now=now)
        if ok:
            self._metrics.increment("jobs_canceled", tenant_id)
        return ok

    def status_summary(self, tenant_id: str) -> dict[str, Any]:
        if self._tenants.get(tenant_id) is None:
            raise PermissionError_(f"Unknown or inactive tenant: {tenant_id}")
        return {
            "tenant_id": tenant_id,
            "counts": self._store.count_by_status(tenant_id=tenant_id),
            "metrics": self._metrics.snapshot(),
        }
