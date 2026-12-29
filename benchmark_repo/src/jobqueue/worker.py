from __future__ import annotations

import time

from .metrics import MetricsCollector
from .models import Job
from .queue_store import QueueStore
from .webhook_dispatcher import WebhookDispatcher


class Worker:
    def __init__(
        self,
        worker_id: str,
        store: QueueStore,
        dispatcher: WebhookDispatcher,
        metrics: MetricsCollector | None = None,
        lease_seconds: float = 30.0,
    ) -> None:
        self.worker_id = worker_id
        self._store = store
        self._dispatcher = dispatcher
        self._metrics = metrics
        self._lease_seconds = lease_seconds

    def process_one(self, *, now: float | None = None) -> Job | None:
        job = self._store.claim_next(self.worker_id, lease_seconds=self._lease_seconds, now=now)
        if job is None:
            return None
        result = self._dispatcher.deliver(job)
        done_time = time.time() if now is None else now
        if result.ok:
            if self._store.mark_succeeded(job.job_id, self.worker_id, now=done_time):
                if self._metrics:
                    self._metrics.increment("jobs_succeeded", job.tenant_id)
        else:
            new_status = self._store.mark_failed(
                job.job_id,
                self.worker_id,
                result.error or "delivery_failed",
                now=done_time,
            )
            if self._metrics:
                self._metrics.increment("jobs_failed", job.tenant_id)
                if new_status and new_status.value == "dead_letter":
                    self._metrics.increment("jobs_dead_letter", job.tenant_id)
        return job
