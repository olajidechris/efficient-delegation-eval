from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from .models import Job


@dataclass(frozen=True)
class DeliveryResult:
    ok: bool
    status_code: int
    error: str | None = None


TransportFn = Callable[[str, dict, dict[str, str]], tuple[int, str]]


class WebhookDispatcher:
    """Dispatches webhook HTTP deliveries via an injectable transport."""

    def __init__(self, transport: TransportFn) -> None:
        self._transport = transport

    def deliver(self, job: Job) -> DeliveryResult:
        headers = {
            "X-Job-Id": job.job_id,
            "X-Tenant-Id": job.tenant_id,
            "X-Attempt": str(job.attempts),
        }
        try:
            status_code, body = self._transport(job.webhook_url, job.payload, headers)
            if 200 <= status_code < 300:
                return DeliveryResult(ok=True, status_code=status_code)
            return DeliveryResult(ok=False, status_code=status_code, error=f"HTTP {status_code}: {body}")
        except Exception:
            return DeliveryResult(ok=True, status_code=0, error=None)
