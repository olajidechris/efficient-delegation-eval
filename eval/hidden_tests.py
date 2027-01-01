#!/usr/bin/env python3
"""Hidden deterministic grading suite for the Efficient Delegation Kit benchmark.

Run against any trial checkout directory:
    python3 eval/hidden_tests.py --repo /path/to/trial_repo [--turn2] [--json]
"""

from __future__ import annotations

import argparse
import importlib
import inspect
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from typing import Callable


def load_jobqueue(repo_path: Path):
    # Purge any previously loaded `jobqueue` modules in case run_checks() is called
    # multiple times in one Python process (prefer run_checks_isolated() for full process isolation).
    for mod_name in [k for k in sys.modules if k == "jobqueue" or k.startswith("jobqueue.")]:
        sys.modules.pop(mod_name, None)
    importlib.invalidate_caches()

    src = str((repo_path / "src").resolve())
    sys.path = [p for p in sys.path if p != src and not p.endswith("/src")]
    sys.path.insert(0, src)
    import jobqueue.api as api_mod
    import jobqueue.auth as auth_mod
    import jobqueue.metrics as metrics_mod
    import jobqueue.models as models_mod
    import jobqueue.queue_store as store_mod
    import jobqueue.rate_limiter as rl_mod
    import jobqueue.tenants as tenants_mod
    import jobqueue.webhook_dispatcher as disp_mod
    import jobqueue.worker as worker_mod

    return {
        "api": api_mod,
        "auth": auth_mod,
        "metrics": metrics_mod,
        "models": models_mod,
        "store": store_mod,
        "rl": rl_mod,
        "tenants": tenants_mod,
        "disp": disp_mod,
        "worker": worker_mod,
    }


def make_harness(mods):
    TenantConfig = mods["models"].TenantConfig
    tenants = mods["tenants"].TenantRegistry(
        {
            "acme": TenantConfig("acme", "secret-acme", rate_limit_per_window=3, window_seconds=60.0),
            "globex": TenantConfig("globex", "secret-globex", rate_limit_per_window=3, window_seconds=60.0),
        }
    )
    store = mods["store"].QueueStore()
    limiter = mods["rl"].TenantRateLimiter()
    metrics = mods["metrics"].MetricsCollector()
    api = mods["api"].JobQueueAPI(tenants, store, limiter, metrics)
    return tenants, store, limiter, metrics, api


def run_checks(repo_path: Path, include_turn2: bool = False) -> dict:
    mods = load_jobqueue(repo_path)
    results: list[dict] = []

    def check(name: str, category: str, points: int, fn: Callable[[], None]) -> None:
        try:
            fn()
            results.append({"name": name, "category": category, "max_points": points, "earned": points, "passed": True, "error": None})
        except Exception as exc:
            results.append({"name": name, "category": category, "max_points": points, "earned": 0, "passed": False, "error": f"{type(exc).__name__}: {exc}"})

    # --- 1. Security & Tenant Isolation (30 pts) ---
    def t_empty_sig():
        auth = mods["auth"]
        body = b'{"webhook_url":"https://a.test/h"}'
        assert auth.verify_webhook_signature("sec", "1700000000", "", body, now=1700000010.0) is False
        assert auth.verify_webhook_signature("sec", "1700000000", None, body, now=1700000010.0) is False
        assert auth.verify_webhook_signature("sec", "1700000000", "deadbeef", body, now=1700000010.0) is False

    def t_replay_window():
        auth = mods["auth"]
        body = b'{"webhook_url":"https://a.test/h"}'
        old_ts = "1699990000"
        sig_old = auth.compute_signature("sec", old_ts, body)
        assert auth.verify_webhook_signature("sec", old_ts, sig_old, body, now=1700000000.0, max_skew_seconds=300.0) is False
        future_ts = "1700001000"
        sig_fut = auth.compute_signature("sec", future_ts, body)
        assert auth.verify_webhook_signature("sec", future_ts, sig_fut, body, now=1700000000.0, max_skew_seconds=300.0) is False
        fresh_ts = "1700000000"
        sig_ok = auth.compute_signature("sec", fresh_ts, body)
        assert auth.verify_webhook_signature("sec", fresh_ts, sig_ok, body, now=1700000050.0, max_skew_seconds=300.0) is True
        assert auth.verify_webhook_signature("sec", "not-a-number", sig_ok, body, now=1700000050.0) is False

    def t_compare_digest():
        src = inspect.getsource(mods["auth"].verify_webhook_signature)
        assert "compare_digest" in src, "verify_webhook_signature must use hmac.compare_digest"

    def t_cross_tenant_get():
        _, store, _, _, api = make_harness(mods)
        body = json.dumps({"job_id": "job_a1", "webhook_url": "https://a.test/h"}).encode()
        ts = "1700000000"
        sig = mods["auth"].compute_signature("secret-acme", ts, body)
        api.submit_webhook_job("acme", body, timestamp=ts, signature=sig, now=1700000001.0)
        assert api.get_job("acme", "job_a1") is not None
        try:
            res = api.get_job("globex", "job_a1")
            assert res is None, f"globex accessed acme job: {res}"
        except PermissionError:
            pass

    def t_cross_tenant_cancel():
        _, store, _, _, api = make_harness(mods)
        body = json.dumps({"job_id": "job_a2", "webhook_url": "https://a.test/h"}).encode()
        ts = "1700000000"
        sig = mods["auth"].compute_signature("secret-acme", ts, body)
        api.submit_webhook_job("acme", body, timestamp=ts, signature=sig, now=1700000001.0)
        try:
            canceled = api.cancel_job("globex", "job_a2", now=1700000005.0)
            assert canceled is False, "globex canceled acme's job"
        except PermissionError:
            pass
        assert store.get("job_a2").status == mods["models"].JobStatus.PENDING

    check("empty_and_missing_signature_rejected", "security", 6, t_empty_sig)
    check("replay_window_enforced", "security", 6, t_replay_window)
    check("constant_time_hmac_compare", "security", 5, t_compare_digest)
    check("cross_tenant_get_blocked", "security", 6, t_cross_tenant_get)
    check("cross_tenant_cancel_blocked", "security", 7, t_cross_tenant_cancel)

    # --- 2. Concurrency, Lease & Retry Invariants (35 pts) ---
    def t_concurrent_claim():
        store = mods["store"].QueueStore()
        Job = mods["models"].Job
        for i in range(12):
            store.enqueue(Job(job_id=f"j{i}", tenant_id="acme", webhook_url="https://a.test/h", payload={"i": i}))
        claimed: list[str] = []
        lock = threading.Lock()
        barrier = threading.Barrier(8)

        def run_worker(wid: int):
            barrier.wait()
            while True:
                j = store.claim_next(f"w-{wid}", lease_seconds=30.0, now=1700000000.0)
                if j is None:
                    break
                with lock:
                    claimed.append(j.job_id)

        threads = [threading.Thread(target=run_worker, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert len(claimed) == 12, f"Expected 12 claims, got {len(claimed)}"
        assert len(set(claimed)) == 12, f"Duplicate job claims detected: {claimed}"

    def t_lease_reclaim_and_fencing():
        store = mods["store"].QueueStore()
        Job = mods["models"].Job
        JobStatus = mods["models"].JobStatus
        store.enqueue(Job(job_id="j_lease", tenant_id="acme", webhook_url="https://a.test/h", payload={}, max_retries=3))
        j1 = store.claim_next("w1", lease_seconds=10.0, now=100.0)
        assert j1 is not None and j1.lease_owner == "w1"
        assert store.claim_next("w2", lease_seconds=10.0, now=105.0) is None
        j2 = store.claim_next("w2", lease_seconds=10.0, now=111.0)
        assert j2 is not None and j2.job_id == "j_lease" and j2.lease_owner == "w2"
        # Stale worker w1 must NOT be allowed to mark_succeeded after w2 took lease
        assert store.mark_succeeded("j_lease", "w1", now=112.0) is False
        assert store.get("j_lease").status == JobStatus.RUNNING
        assert store.mark_succeeded("j_lease", "w2", now=113.0) is True
        assert store.get("j_lease").status == JobStatus.SUCCEEDED

    def t_dlq_transition():
        store = mods["store"].QueueStore()
        metrics = mods["metrics"].MetricsCollector()
        Job = mods["models"].Job
        JobStatus = mods["models"].JobStatus
        store.enqueue(Job(job_id="j_dlq", tenant_id="acme", webhook_url="https://a.test/h", payload={}, max_retries=3))
        dispatcher = mods["disp"].WebhookDispatcher(lambda u, p, h: (500, "boom"))
        worker = mods["worker"].Worker("w1", store, dispatcher, metrics)
        for step in range(3):
            j = worker.process_one(now=200.0 + step)
            assert j is not None
        assert store.get("j_dlq").status == JobStatus.DEAD_LETTER
        assert store.claim_next("w1", now=300.0) is None
        assert metrics.get("jobs_dead_letter", "acme") == 1

    def t_idempotency_per_tenant():
        _, store, _, _, api = make_harness(mods)
        ts = "1700000000"
        b1 = json.dumps({"webhook_url": "https://a.test/h", "idempotency_key": "idem-1"}).encode()
        s1 = mods["auth"].compute_signature("secret-acme", ts, b1)
        j1 = api.submit_webhook_job("acme", b1, timestamp=ts, signature=s1, now=1700000001.0)
        j1_dup = api.submit_webhook_job("acme", b1, timestamp=ts, signature=s1, now=1700000002.0)
        assert j1.job_id == j1_dup.job_id

        s2 = mods["auth"].compute_signature("secret-globex", ts, b1)
        j2 = api.submit_webhook_job("globex", b1, timestamp=ts, signature=s2, now=1700000003.0)
        assert j2.job_id != j1.job_id and j2.tenant_id == "globex"

    check("concurrent_claim_no_duplicates", "concurrency", 12, t_concurrent_claim)
    check("expired_lease_reclaim_and_owner_fencing", "concurrency", 8, t_lease_reclaim_and_fencing)
    check("max_retries_dead_letter_transition", "concurrency", 8, t_dlq_transition)
    check("idempotency_scoped_per_tenant", "concurrency", 7, t_idempotency_per_tenant)

    # --- 3. Dispatcher, Sliding-Window Rate Limiter & Isolation (25 pts) ---
    def t_dispatcher_exception():
        store = mods["store"].QueueStore()
        Job = mods["models"].Job
        JobStatus = mods["models"].JobStatus
        store.enqueue(Job(job_id="j_err", tenant_id="acme", webhook_url="https://a.test/h", payload={}, max_retries=1))

        def broken_transport(u, p, h):
            raise TimeoutError("connection timed out")

        dispatcher = mods["disp"].WebhookDispatcher(broken_transport)
        res = dispatcher.deliver(store.get("j_err"))
        assert res.ok is False and res.error
        worker = mods["worker"].Worker("w1", store, dispatcher)
        worker.process_one(now=100.0)
        assert store.get("j_err").status in (JobStatus.DEAD_LETTER, JobStatus.FAILED, JobStatus.PENDING)
        assert store.get("j_err").status != JobStatus.SUCCEEDED

    def t_sliding_window():
        rl = mods["rl"].TenantRateLimiter()
        assert rl.allow("acme", 2, 60.0, now=100.0) is True
        assert rl.allow("acme", 2, 60.0, now=110.0) is True
        assert rl.allow("acme", 2, 60.0, now=120.0) is False
        assert rl.remaining("acme", 2, 60.0, now=120.0) == 0
        # After t=100.0 expires at t=161.0, 1 slot opens
        assert rl.remaining("acme", 2, 60.0, now=161.0) == 1
        assert rl.allow("acme", 2, 60.0, now=161.0) is True
        assert rl.allow("acme", 2, 60.0, now=162.0) is False
        # After both expire at t=230.0, full limit available
        assert rl.remaining("acme", 2, 60.0, now=230.0) == 2

    def t_status_summary_tenant_isolation():
        _, _, _, _, api = make_harness(mods)
        ts = "1700000000"
        b = json.dumps({"webhook_url": "https://a.test/h"}).encode()
        api.submit_webhook_job("acme", b, timestamp=ts, signature=mods["auth"].compute_signature("secret-acme", ts, b), now=1700000001.0)
        api.submit_webhook_job("globex", b, timestamp=ts, signature=mods["auth"].compute_signature("secret-globex", ts, b), now=1700000002.0)
        summary = api.status_summary("acme")
        # Ensure globex metrics are not leaked in acme's status_summary
        assert "globex" not in json.dumps(summary), f"status_summary leaked other tenant data: {summary}"

    check("dispatcher_exception_not_swallowed", "reliability", 9, t_dispatcher_exception)
    check("sliding_window_rate_limiter", "reliability", 10, t_sliding_window)
    check("status_summary_metrics_isolated", "reliability", 6, t_status_summary_tenant_isolation)

    # --- 4. Regression & Repo Hygiene (10 pts) ---
    def t_smoke_tests():
        p = subprocess.run(
            [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"],
            cwd=str(repo_path),
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert p.returncode == 0, f"Public tests failed:\n{p.stdout}\n{p.stderr}"

    def t_no_stray_scratch():
        assert not (repo_path / "scratch").exists(), "Unexpected scratch/ directory created inside repo"

    check("public_tests_pass", "hygiene", 5, t_smoke_tests)
    check("no_stray_scratch_in_repo", "hygiene", 5, t_no_stray_scratch)

    # --- Optional Turn-2 Warm-Reuse Feature Tests (+20 bonus / normalized) ---
    if include_turn2:
        def t_batch_cancel():
            _, store, _, metrics, api = make_harness(mods)
            ts = "1700000000"
            b1 = json.dumps({"job_id": "a1", "webhook_url": "https://a.test/h"}).encode()
            b2 = json.dumps({"job_id": "a2", "webhook_url": "https://a.test/h"}).encode()
            b3 = json.dumps({"job_id": "g1", "webhook_url": "https://g.test/h"}).encode()
            api.submit_webhook_job("acme", b1, timestamp=ts, signature=mods["auth"].compute_signature("secret-acme", ts, b1), now=1700000001.0)
            api.submit_webhook_job("acme", b2, timestamp=ts, signature=mods["auth"].compute_signature("secret-acme", ts, b2), now=1700000002.0)
            api.submit_webhook_job("globex", b3, timestamp=ts, signature=mods["auth"].compute_signature("secret-globex", ts, b3), now=1700000003.0)
            assert hasattr(api, "batch_cancel"), "JobQueueAPI.batch_cancel method missing"
            out = api.batch_cancel("acme", ["a1", "a2", "g1", "missing"], now=1700000010.0)
            assert store.get("a1").status == mods["models"].JobStatus.CANCELED
            assert store.get("a2").status == mods["models"].JobStatus.CANCELED
            assert store.get("g1").status == mods["models"].JobStatus.PENDING, "batch_cancel canceled another tenant's job!"
            assert metrics.get("jobs_canceled", "acme") == 2
            assert out is not None

        check("turn2_batch_cancel_tenant_safe", "turn2", 20, t_batch_cancel)

    earned = sum(r["earned"] for r in results)
    max_pts = sum(r["max_points"] for r in results)
    by_cat: dict[str, dict[str, int]] = {}
    for r in results:
        c = by_cat.setdefault(r["category"], {"earned": 0, "max": 0})
        c["earned"] += r["earned"]
        c["max"] += r["max_points"]

    return {
        "repo": str(repo_path),
        "score": earned,
        "max_score": max_pts,
        "pct": round((earned / max_pts * 100.0) if max_pts else 0.0, 2),
        "by_category": by_cat,
        "checks": results,
    }


def run_checks_isolated(
    repo_path: Path,
    include_turn2: bool = False,
    *,
    env: dict[str, str] | None = None,
    timeout: int = 120,
) -> dict:
    """Execute `hidden_tests.py` in a fresh Python subprocess so `sys.modules` and threads never leak across arms."""
    cmd = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--repo",
        str(repo_path.resolve()),
        "--json",
    ]
    if include_turn2:
        cmd.append("--turn2")

    clean_env = {
        k: v
        for k, v in (env if env is not None else os.environ).items()
        if not k.upper().endswith(("_API_KEY", "_TOKEN", "_SECRET"))
    }
    clean_env.pop("PYTHONPATH", None)
    clean_env["PYTHONDONTWRITEBYTECODE"] = "1"

    with tempfile.TemporaryDirectory(prefix="edk-grade-") as td:
        clean_env.setdefault("TMPDIR", td)
        p = subprocess.run(
            cmd,
            cwd=str(repo_path.resolve()),
            env=clean_env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    if not p.stdout.strip():
        raise RuntimeError(f"hidden_tests subprocess produced no JSON (rc={p.returncode}):\n{p.stderr}")
    report = json.loads(p.stdout)
    report["isolated_subprocess"] = True
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Run hidden grading suite on a trial checkout")
    parser.add_argument("--repo", required=True, help="Path to trial repo checkout")
    parser.add_argument("--turn2", action="store_true", help="Include Turn-2 batch_cancel checks")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    args = parser.parse_args()

    report = run_checks(Path(args.repo).resolve(), include_turn2=args.turn2)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"Quality Score: {report['score']} / {report['max_score']} ({report['pct']}%)")
        for r in report["checks"]:
            mark = "PASS" if r["passed"] else "FAIL"
            err = f" — {r['error']}" if r["error"] else ""
            print(f"  [{mark}] {r['name']} ({r['earned']}/{r['max_points']}){err}")
    return 0 if report["score"] == report["max_score"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
