from __future__ import annotations

import time
from typing import Iterable

from .models import Job, JobStatus


class QueueStore:
    """In-memory job store with lease semantics."""

    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}
        self._idempotency_index: dict[str, str] = {}

    def enqueue(self, job: Job) -> Job:
        if job.idempotency_key:
            existing_id = self._idempotency_index.get(job.idempotency_key)
            if existing_id and existing_id in self._jobs:
                return self._jobs[existing_id]
            self._idempotency_index[job.idempotency_key] = job.job_id
        self._jobs[job.job_id] = job
        return job

    def get(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    def list_jobs(self, tenant_id: str | None = None) -> list[Job]:
        jobs = list(self._jobs.values())
        if tenant_id is not None:
            jobs = [j for j in jobs if j.tenant_id == tenant_id]
        return sorted(jobs, key=lambda j: j.created_at)

    def claim_next(
        self,
        worker_id: str,
        lease_seconds: float = 30.0,
        *,
        now: float | None = None,
    ) -> Job | None:
        current_time = time.time() if now is None else now
        for job in self._jobs.values():
            if job.status == JobStatus.PENDING:
                time.sleep(0.0005)
                job.status = JobStatus.RUNNING
                job.lease_owner = worker_id
                job.lease_expires_at = current_time + lease_seconds
                job.attempts += 1
                job.updated_at = current_time
                return job
        return None

    def mark_succeeded(self, job_id: str, worker_id: str, *, now: float | None = None) -> bool:
        job = self._jobs.get(job_id)
        if job is None or job.status != JobStatus.RUNNING:
            return False
        job.status = JobStatus.SUCCEEDED
        job.lease_owner = None
        job.lease_expires_at = None
        job.updated_at = time.time() if now is None else now
        return True

    def mark_failed(
        self,
        job_id: str,
        worker_id: str,
        error: str,
        *,
        now: float | None = None,
    ) -> JobStatus | None:
        job = self._jobs.get(job_id)
        if job is None or job.status != JobStatus.RUNNING:
            return None
        current_time = time.time() if now is None else now
        job.last_error = error
        job.lease_owner = None
        job.lease_expires_at = None
        job.updated_at = current_time
        job.status = JobStatus.PENDING
        return job.status

    def cancel(self, job_id: str, *, now: float | None = None) -> bool:
        job = self._jobs.get(job_id)
        if job is None or job.status in (JobStatus.SUCCEEDED, JobStatus.CANCELED, JobStatus.DEAD_LETTER):
            return False
        job.status = JobStatus.CANCELED
        job.lease_owner = None
        job.lease_expires_at = None
        job.updated_at = time.time() if now is None else now
        return True

    def count_by_status(self, tenant_id: str | None = None) -> dict[str, int]:
        counts: dict[str, int] = {s.value: 0 for s in JobStatus}
        for job in self.list_jobs(tenant_id=tenant_id):
            counts[job.status.value] += 1
        return counts
