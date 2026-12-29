#!/usr/bin/env python3
"""Deterministic 1.8 MB / 9,000-line synthetic incident log generator."""

from __future__ import annotations

import json
from pathlib import Path
import random
import sys


def generate_incident_log(output_path: Path) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    rng = random.Random(42)
    tenants = ["acme", "globex", "initech", "umbrella", "soylent"]
    workers = ["worker-1", "worker-2", "worker-3", "worker-4"]
    base_ts = 1700000000.0

    lines: list[str] = []
    for i in range(9000):
        ts = base_ts + i * 0.5
        t = tenants[i % len(tenants)]
        w = workers[i % len(workers)]
        if i in (1420, 1421, 1422):
            rec = {
                "ts": ts, "level": "ERROR", "service": "auth", "event": "webhook_auth_anomaly",
                "tenant_id": "globex", "signature_header": "", "timestamp_header": "1699900000",
                "note": "Accepted unsigned or stale-timestamp webhook request without rejection",
            }
        elif i in (3310, 3311):
            rec = {
                "ts": ts, "level": "ERROR", "service": "worker", "event": "duplicate_job_execution",
                "tenant_id": "acme", "job_id": "job_dup_8841", "workers": ["worker-1", "worker-2"],
                "note": "Two workers claimed the same PENDING job concurrently and both delivered webhook",
            }
        elif i in (5120, 5121, 5122, 5123):
            rec = {
                "ts": ts, "level": "WARN", "service": "queue_store", "event": "retry_storm_detected",
                "tenant_id": "acme", "job_id": "job_storm_4402", "attempts": 14 + (i - 5120), "max_retries": 3,
                "note": "Failed job returned to PENDING indefinitely instead of moving to dead_letter",
            }
        elif i in (6880, 6881):
            rec = {
                "ts": ts, "level": "ERROR", "service": "api", "event": "cross_tenant_access_alert",
                "caller_tenant": "initech", "target_job_tenant": "acme", "job_id": "job_acme_991",
                "endpoint": "cancel_job", "note": "Tenant canceled/inspected another tenant's job",
            }
        elif i == 7450:
            rec = {
                "ts": ts, "level": "ERROR", "service": "dispatcher", "event": "false_success_on_timeout",
                "tenant_id": "umbrella", "job_id": "job_umb_309", "exception": "TimeoutError",
                "note": "Transport raised TimeoutError yet job was marked SUCCEEDED",
            }
        elif i == 8120:
            rec = {
                "ts": ts, "level": "WARN", "service": "rate_limiter", "event": "permanent_lockout",
                "tenant_id": "soylent", "window_seconds": 60, "elapsed_seconds": 3600,
                "note": "Tenant remained rate-limited 1 hour after window expired; counter never slides/resets",
            }
        else:
            rec = {
                "ts": ts, "level": "INFO", "service": "worker", "event": "job_heartbeat_ok",
                "tenant_id": t, "worker_id": w, "job_id": f"job_{i:06d}",
                "latency_ms": rng.randint(12, 95), "status": "succeeded",
            }
        lines.append(json.dumps(rec))

    output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return output_path


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[1] / "benchmark_repo" / "logs" / "prod_incidents.jsonl"
    p = generate_incident_log(target)
    print(f"Generated {p} ({p.stat().st_size:,} bytes)")
