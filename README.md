# Efficient Delegation Eval

An open, zero-dependency, **hermetic & parallelized 4-arm evaluation harness** for comparing [Efficient Delegation Kit](https://github.com/olajidechris/efficient-delegation-kit) against Antigravity's built-in **Default**, **Orchestrator**, and **Swarm** modes on **deterministic code quality (`0–100`)** and **real token/cost efficiency (`Q / $`)** parsed from Antigravity `transcript.jsonl` trees.

## The 4 Evaluated Arms

| Arm | Mode / Configuration | Isolated `$HOME` Plugin State |
| --- | --- | --- |
| `default` | Steady primary model (e.g. `gemini-4-neon-high`) | Empty (`[]`) |
| `orchestrator` | Built-in `Orchestrator` (e.g. `gemini-pro-orchestrator-neon`) | Empty (`[]`) |
| `swarm` | `/swarm` mode on the same primary model | Empty (`[]`), `/swarm` enabled |
| `delegation-kit` | Same steady primary model as `default` | `efficient-delegation-kit` **only** |

## Hermetic Sandbox & Parallel Execution Guarantees

Every `(task, arm)` trial runs inside its own `0700` sandbox under `~/.cache/edk-eval/runs/<run_id>/<task_id>__<arm>/` (strictly **outside** this repository and **outside** `/tmp`), eliminating cross-arm leakage and enabling concurrent execution (`--parallel 4`):

1. **Per-Trial Isolated `$HOME` + `--no-server --sandbox`:** Never toggles or mutates your live `~/.gemini` plugins or attaches to a shared `agy server` daemon. Unrelated global plugins, MCP servers, conversation history, and `~/.gemini/edk-models.json` are excluded so every arm starts from a clean slate.
2. **Standard `$GEMINI_API_KEY` Auth & Grader Secret Scrubbing:** When `$GEMINI_API_KEY` is set, each trial's isolated `$HOME` automatically configures `{"modelProvider": "gemini"}` in `settings.json` (and adapts unavailable `Helium` subagent pool slots to `Hydrogen` for direct Gemini API endpoints), while **scrubbing all API keys and tokens** from post-run test-grading subprocesses.
3. **Git-History & Test-Oracle Scrubbing:** External OSS tasks materialize ONLY the `base_commit` tree via `git archive` into a fresh single-commit git repository with zero `origin` remotes and zero future commits in `.git/objects`. Held-out gold test patches live outside the sandbox and are applied exclusively to a disposable post-run `grading_workspace/` clone after resetting colliding test files.
4. **Fresh-Subprocess Grading:** Both `eval/hidden_tests.py` and external `pytest` / `vitest` / `go test` suites execute in isolated child processes—preventing in-process Python `sys.modules` caching across arms.
5. **100% Isolated-Brain Transcript Harvesting:** Because each trial starts with an empty private `brain/` directory, `eval/transcript_scorer.py` deterministically captures the root conversation plus every subagent, nested helper, and `/swarm` worker transcript with zero cross-trial bleed.

## Multi-Tier Benchmark Suite (`eval/tasks.json`)

List all bundled tasks with `python3 eval/run_eval.py list-tasks`:

| Task ID | Tier | Lang | Turn 2 | Source / Why It Stresses 4-Arm Delegation |
| --- | --- | :---: | :---: | --- |
| `bundled-jobqueue` | `tier0-smoke` | Python (stdlib) | Yes | Zero-dep backend baseline: 1.8 MB noisy JSONL incident triage + 6 cross-module auth/lease/rate-limit bugs + Turn-2 `batch_cancel` |
| `bundled-ts-tailwind-console` | `tier0-smoke` | TypeScript + TailwindCSS + HTML5 | Yes | Zero-dep frontend baseline (Node 22 native `.ts`, `0` installs): 1.5 MB RUM/a11y/CSP log triage + XSS/URL sanitization, responsive/dark-mode/`focus-visible` Tailwind utilities, modal/table ARIA semantics, URL query hydration, and Turn-2 sticky Tailwind bulk-action bar |
| `swebench-pro-qutebrowser-guiprocess` | `tier1-swebench-pro` | Python | No | `ScaleAI/SWE-bench_Pro` v2 (HARD-51): multi-module sentinel retention, timer signals, `qute://process`, and completion filtering |
| `swebench-pro-flipt-otel-metrics` | `tier1-swebench-pro` | Go | No | `ScaleAI/SWE-bench_Pro` v2 (HARD-51): config deserialization + OTLP/Prometheus exporter factory + `sync.Once` concurrency guard (`<3s` `go test`) |
| `litellm-mcp-log-redaction` | `tier2-prod-ai` | Python | Yes | `BerriAI/litellm#60792` (`250k+` LoC): MCP tool argument & error redaction across 8 logging/proxy/spend/Responses modules + 4 unit suites |
| `prefect-concurrency-inactive-leases` | `tier2-prod-python` | Python | Yes | `PrefectHQ/prefect#23675` (`150k+` LoC): client schemas, sync/async concurrency lease loops, v1/v2 server endpoints, and 5 `pytest` suites |
| `pydantic-ai-bedrock-betas-timeout` | `tier2-prod-ai` | Python | No | `pydantic/pydantic-ai#20867` (`60k+` LoC): `AsyncAnthropicBedrock` beta header merging + `server_timeout` finish-reason fallback mapping |
| `langfuse-datatable-inline-error-retry` | `tier2-prod-ts` | TypeScript + TailwindCSS + HTML/JSX | No | `langfuse/langfuse#22041` (`100k+` LoC Next.js monorepo): sticky horizontal-viewport Tailwind `ErrorBanner` + `Retry` inside `DataTable` across 11 component/hook/page files + offline Vitest client DOM tests |
| `langfuse-hipaa-sentry-pii-redaction` | `tier2-prod-ts` | TypeScript | No | `langfuse/langfuse#21119` (`100k+` LoC Next.js monorepo): HIPAA Replay disabling & PII URL/span email redaction with fast offline Vitest client suites |

## Quickstart (Parallel Execution)

```bash
export GEMINI_API_KEY="your-gemini-api-key"

# List all available tasks and tiers
python3 eval/run_eval.py list-tasks

# Run all arms in parallel across the zero-dep Tier-0 baselines (Python + TypeScript/Tailwind/HTML5)
python3 eval/run_eval.py run --parallel 8 --turn2

# Run the SWE-bench Pro HARD-51 anchor tier or specific production tasks in parallel
python3 eval/run_eval.py run --tier tier1-swebench-pro --parallel 4
python3 eval/run_eval.py run --tasks prefect-concurrency-inactive-leases litellm-mcp-log-redaction --parallel 4 --turn2

# Compare Gemini Carbon High across arms
python3 eval/run_eval.py run --parallel 4 --turn2 --base-model gemini-4-carbon-high
```

## Importing Additional Tasks (`eval/import_tasks.py`)

Import additional post-cutoff GitHub PRs or `SWE-bench Pro` / `FeatureBench` JSONL slices (automatically enforcing `>= 3` changed files and `>= 120` changed lines so tasks don't collapse below the inline delegation gate):

```bash
# Import a merged multi-file GitHub PR
python3 eval/import_tasks.py github-pr --repo PrefectHQ/prefect --pr 24086 --tier tier2-prod-python

# Import filtered multi-file tasks from a SWE-bench Pro or FeatureBench JSONL export
python3 eval/import_tasks.py dataset-jsonl --input /path/to/featurebench.jsonl --tier tier1-featurebench --min-files 3 --min-lines 150 --limit 5
```

## Running Harness Isolation Tests

```bash
python3 -m unittest discover -s tests -v
```

## License

Apache 2.0
