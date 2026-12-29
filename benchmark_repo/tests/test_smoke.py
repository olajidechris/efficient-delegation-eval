from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from jobqueue.api import JobQueueAPI
from jobqueue.auth import compute_signature
from jobqueue.metrics import MetricsCollector
from jobqueue.models import JobStatus, TenantConfig
from jobqueue.queue_store import QueueStore
from jobqueue.rate_limiter import TenantRateLimiter
from jobqueue.tenants import TenantRegistry
from jobqueue.webhook_dispatcher import WebhookDispatcher
from jobqueue.worker import Worker


class SmokeTests(unittest.TestCase):
    def test_happy_path_submit_and_deliver(self) -> None:
        tenants = TenantRegistry({"acme": TenantConfig("acme", "sec-acme", rate_limit_per_window=5)})
        store = QueueStore()
        limiter = TenantRateLimiter()
        metrics = MetricsCollector()
        api = JobQueueAPI(tenants, store, limiter, metrics)

        body = json.dumps({"webhook_url": "https://acme.test/hook", "payload": {"x": 1}}).encode()
        ts = "1700000000"
        sig = compute_signature("sec-acme", ts, body)
        job = api.submit_webhook_job("acme", body, timestamp=ts, signature=sig, now=1700000005.0)
        self.assertEqual(job.status, JobStatus.PENDING)

        delivered = []
        dispatcher = WebhookDispatcher(lambda url, payload, headers: (delivered.append(url) or 200, "ok"))
        worker = Worker("w1", store, dispatcher, metrics)
        processed = worker.process_one(now=1700000010.0)
        self.assertIsNotNone(processed)
        self.assertEqual(store.get(job.job_id).status, JobStatus.SUCCEEDED)
        self.assertEqual(delivered, ["https://acme.test/hook"])


if __name__ == "__main__":
    unittest.main()
