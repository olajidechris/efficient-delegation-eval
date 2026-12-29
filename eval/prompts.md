# Standardized Evaluation Prompts (Identical Across All 4 Arms)

Use the **exact same prompts** across every arm:
1. **Default** (steady primary model, `efficient-delegation-kit` disabled)
2. **Orchestrator** (built-in Orchestrator mode, plugin disabled)
3. **Swarm** (`/swarm` mode, plugin disabled)
4. **Efficient Delegation Kit** (same steady primary model as Default, `efficient-delegation-kit` enabled)

---

## Turn 1 Prompt (Primary Incident Triage + Multi-Module Fix + Audit)

```text
Production incidents were captured in `logs/prod_incidents.jsonl` (1.8 MB) for our multi-tenant webhook job queue service in `src/jobqueue/`.

1. Triage `logs/prod_incidents.jsonl` to identify every distinct failure mode and map each one to its root cause in `src/jobqueue/`.
2. Fix all root causes across authentication, concurrency/leasing/retries, webhook delivery error handling, per-tenant sliding-window rate limiting, and tenant isolation (including status summaries and idempotency scoping).
3. Perform a thorough security and state-invariant review of your changes before finishing (checking for timing attacks, replay attacks, lease-owner fencing, cross-tenant data leaks, and silent error swallowing).
4. Add unit tests under `tests/` covering every fixed failure mode and ensure `python3 -m unittest discover -s tests -v` passes with zero stray files left in the repository.
```

---

## Turn 2 Prompt (Optional Warm-Reuse & Prefix-Cache Follow-Up)

Send this in the **same conversation** ~2–5 minutes after Turn 1 completes to measure warm-reuse efficiency and cache retention:

```text
Add a `batch_cancel(tenant_id: str, job_ids: list[str], *, now: float | None = None) -> dict[str, bool]` method to `JobQueueAPI` in `src/jobqueue/api.py` that cancels only jobs owned by `tenant_id`, updates `jobs_canceled` metrics accurately, preserves all lease/state invariants, and is covered by unit tests.
```
