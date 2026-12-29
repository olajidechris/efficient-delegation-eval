# Efficient Delegation Eval

An open, zero-dependency **4-arm benchmark and evaluation harness** for comparing [Efficient Delegation Kit](https://github.com/olajidechris/efficient-delegation-kit) against Antigravity's built-in **Default**, **Orchestrator**, and **Swarm** modes on **deterministic code quality (0–100)** and **real token/cost efficiency** parsed directly from Antigravity `transcript.jsonl` trees.

## The 4 Evaluated Arms

| Arm | Mode / Configuration | Plugin State |
| --- | --- | --- |
| `default` | Steady primary model (e.g. `gemini-4-neon-high`) | `efficient-delegation-kit` off, `swarm` off |
| `orchestrator` | Built-in `Orchestrator` (e.g. `gemini-pro-orchestrator-neon`) | `efficient-delegation-kit` off, `swarm` off |
| `swarm` | `/swarm` mode on the same primary model | `efficient-delegation-kit` off, `swarm` on |
| `delegation-kit` | Same steady primary model as `default` | `efficient-delegation-kit` **on**, `swarm` off |

## Bundled Benchmark Task (`benchmark_repo/`)

A Python 3 stdlib **Multi-Tenant Webhook & Job Queue Service** (`src/jobqueue/`) designed to exercise every multi-agent dimension fairly:
- **Noisy Recon (`logs/prod_incidents.jsonl`, 1.8 MB / 9,000 lines, generated deterministically on `prepare`):** 6 correlated failure clusters buried in 99.8% routine telemetry.
- **Cross-Module Root Causes:** Bugs spanning `auth.py`, `queue_store.py`, `worker.py`, `webhook_dispatcher.py`, `rate_limiter.py`, and `api.py`.
- **Adversarial Security & State-Invariant Grader (`eval/hidden_tests.py`):** Kept outside trial checkouts; grades Security & Tenant Isolation (30 pts), Concurrency/Lease Fencing/DLQ Retries (35 pts), Dispatcher & Sliding-Window Rate Limiter (25 pts), and Hygiene/Regression (10 pts), plus an optional Turn-2 warm-reuse feature (`batch_cancel`, +20 pts).
- **Exact Transcript Telemetry (`eval/transcript_scorer.py`):** Recursively discovers parent + all child/swarm `transcript.jsonl` files across CLI/App/IDE brain directories, reporting uncached input, cache hit %, output tokens, subagent count, wall time, estimated API cost (`$`), and **Quality per Dollar (`Q / $`)**.

## Quickstart (Automated via `agy` CLI)

If `efficient-delegation-kit` is not yet installed, `run_eval.py run` installs it automatically via `agy plugin install https://github.com/olajidechris/efficient-delegation-kit`, toggles plugins cleanly per arm, and restores your original plugin state when finished:

```bash
git clone https://github.com/olajidechris/efficient-delegation-eval
cd efficient-delegation-eval

# Run all 4 arms (Turn 1 + Turn 2 warm-reuse follow-up)
python3 eval/run_eval.py run --force --turn2

# Or compare Gemini Carbon High vs Orchestrator (Carbon)
python3 eval/run_eval.py run --force --turn2 \
  --base-model gemini-4-carbon-high \
  --orchestrator-model gemini-pro-orchestrator
```

## Adapting for Your Own Tasks or Benchmarks

You can run the exact same 4-arm harness on **any** repository and prompt set:
1. Create a `my_prompts.json` with `{"turn1": "...", "turn2": "..."}`.
2. Point `--benchmark-repo` at your template repo and pass `--skip-grader` (or plug your own test script into `eval/hidden_tests.py`):
   ```bash
   python3 eval/run_eval.py run \
     --benchmark-repo /path/to/your-repo \
     --prompts-file ./my_prompts.json \
     --skip-grader --force
   ```
3. Or score any manual Antigravity App/CLI run directly:
   ```bash
   python3 eval/run_eval.py score --arm delegation-kit --repo trials/delegation-kit --conversation-id <UUID>
   python3 eval/run_eval.py compare
   ```

## License

Apache 2.0
