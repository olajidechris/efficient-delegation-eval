from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import time
from typing import Any


class JobStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    DEAD_LETTER = "dead_letter"
    CANCELED = "canceled"


@dataclass
class Job:
    job_id: str
    tenant_id: str
    webhook_url: str
    payload: dict[str, Any]
    idempotency_key: str | None = None
    status: JobStatus = JobStatus.PENDING
    attempts: int = 0
    max_retries: int = 3
    lease_owner: str | None = None
    lease_expires_at: float | None = None
    last_error: str | None = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)


@dataclass(frozen=True)
class TenantConfig:
    tenant_id: str
    signing_secret: str
    rate_limit_per_window: int = 10
    window_seconds: float = 60.0
    active: bool = True
