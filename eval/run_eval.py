#!/usr/bin/env python3
"""Hermetic, parallelized 4-arm evaluation harness for Efficient Delegation Kit.

Subcommands:
  list-tasks  List benchmark tasks & tiers from `eval/tasks.json`
  prepare     Build off-repo, isolated per-trial sandboxes (`workspace/`, `home/`, `tmp/`)
  run         Execute `(task x arm)` matrix in parallel using isolated sandboxes & `$GEMINI_API_KEY`
  score       Grade a completed trial in a fresh subprocess + isolated transcript tree
  compare     Render per-task and aggregate side-by-side Markdown comparison tables
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BENCHMARK_REPO = ROOT / "benchmark_repo"
DEFAULT_PROMPTS_FILE = ROOT / "eval" / "prompts.json"
DEFAULT_TASKS_FILE = ROOT / "eval" / "tasks.json"
DEFAULT_PLUGIN_SOURCE = "https://github.com/olajidechris/efficient-delegation-kit"
DEFAULT_PLUGIN_NAME = "efficient-delegation-kit"
RESULTS_DIR = ROOT / "results"
ARMS = ("default", "orchestrator", "swarm", "delegation-kit")

sys.path.insert(0, str(ROOT / "eval"))
import sandbox  # noqa: E402
import task_grader  # noqa: E402
import transcript_scorer  # noqa: E402

_PRINT_LOCK = threading.Lock()


def _log(msg: str) -> None:
    with _PRINT_LOCK:
        print(msg, flush=True)


def find_agy(override: str | None = None) -> str:
    if override:
        return override
    found = shutil.which("agy")
    if found:
        return found
    candidate = Path.home() / ".gemini" / "bin" / "agy"
    if candidate.exists():
        return str(candidate)
    raise FileNotFoundError("Could not find `agy` binary. Pass --agy-bin /path/to/agy.")


def load_tasks_manifest(tasks_file: Path) -> dict[str, Any]:
    return json.loads(tasks_file.read_text(encoding="utf-8"))


def select_tasks(
    args: argparse.Namespace,
    manifest: dict[str, Any],
) -> list[dict[str, Any]]:
    # Custom ad-hoc single-repo override (`--benchmark-repo` / `--prompts-file`)
    custom_repo = getattr(args, "benchmark_repo", None)
    custom_prompts = getattr(args, "prompts_file", None)
    if custom_repo or custom_prompts:
        repo_path = Path(custom_repo).resolve() if custom_repo else DEFAULT_BENCHMARK_REPO
        prompts_path = Path(custom_prompts).resolve() if custom_prompts else DEFAULT_PROMPTS_FILE
        prompts = json.loads(prompts_path.read_text(encoding="utf-8"))
        is_bundled = repo_path.resolve() == DEFAULT_BENCHMARK_REPO.resolve()
        return [
            {
                "id": "bundled-jobqueue" if is_bundled else repo_path.name,
                "tier": "tier0-smoke" if is_bundled else "custom",
                "title": f"Custom repo ({repo_path.name})",
                "language": "unknown",
                "source_benchmark": "Custom CLI Override",
                "source": {
                    "type": "local",
                    "path": str(repo_path),
                    "generate_incident_log": is_bundled,
                },
                "setup_cmd": None,
                "prompts": prompts,
                "grading": {"type": "bundled_hidden_tests" if is_bundled else "none"},
            }
        ]

    all_tasks: list[dict[str, Any]] = list(manifest.get("tasks") or [])
    by_id = {t["id"]: t for t in all_tasks}

    if getattr(args, "all_tasks", False):
        return all_tasks
    if getattr(args, "tiers", None):
        wanted_tiers = set(args.tiers)
        chosen = [t for t in all_tasks if t.get("tier") in wanted_tiers]
        if not chosen:
            raise ValueError(f"No tasks matched --tier {sorted(wanted_tiers)}")
        return chosen
    if getattr(args, "tasks", None):
        missing = [tid for tid in args.tasks if tid not in by_id]
        if missing:
            raise ValueError(f"Unknown task ID(s): {missing}. Available: {sorted(by_id)}")
        return [by_id[tid] for tid in args.tasks]

    default_ids = manifest.get("default_suite") or ["bundled-jobqueue"]
    return [by_id[tid] for tid in default_ids if tid in by_id]


def query_available_models(
    agy_bin: str,
    *,
    api_key_env: str = "GEMINI_API_KEY",
    inherit_settings: bool = False,
) -> set[str]:
    """Query `agy --no-server models` inside a disposable isolated HOME to preflight model availability."""
    with tempfile.TemporaryDirectory(prefix="edk-preflight-") as td:
        td_path = Path(td)
        home = td_path / "home"
        tmp = td_path / "tmp"
        ws = td_path / "ws"
        tmp.mkdir()
        ws.mkdir()
        sandbox.seed_isolated_home(
            home,
            arm="default",
            plugin_bundle_dir=None,
            inherit_settings=inherit_settings,
            api_key_env=api_key_env,
        )
        env = sandbox.build_isolated_subprocess_env(
            home_dir=home,
            tmp_dir=tmp,
            workspace_dir=ws,
            for_agy=True,
            api_key_env=api_key_env,
        )
        p = subprocess.run(
            [agy_bin, "--no-server", "models"],
            cwd=str(ws),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        if p.returncode != 0:
            return set()
        models: set[str] = set()
        for line in p.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            for part in line.split("\t"):
                if part.strip():
                    models.add(part.strip())
        return models


def parse_agy_json(stdout: str) -> dict[str, Any]:
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                continue
    raise ValueError(f"Could not parse JSON result from agy stdout:\n{stdout[:500]}")


def run_agy_turn(
    agy_bin: str,
    *,
    trial: sandbox.TrialSandbox,
    prompt: str,
    model: str,
    timeout: str,
    api_key_env: str = "GEMINI_API_KEY",
    edk_preset: str | None = None,
    enable_os_sandbox: bool = True,
    resume_id: str | None = None,
) -> dict[str, Any]:
    cmd = [
        agy_bin,
        "--no-server",
        "-p",
        prompt,
        "--model",
        model,
        "--dangerously-skip-permissions",
        "--output-format",
        "json",
        "--print-timeout",
        timeout,
    ]
    if enable_os_sandbox:
        cmd.insert(2, "--sandbox")
    if resume_id:
        cmd.extend(["--resume", resume_id])

    env = sandbox.build_isolated_subprocess_env(
        home_dir=trial.home_dir,
        tmp_dir=trial.tmp_dir,
        workspace_dir=trial.workspace_dir,
        edk_preset=edk_preset if trial.arm == "delegation-kit" else None,
        for_agy=True,
        api_key_env=api_key_env,
    )

    p = subprocess.run(cmd, cwd=str(trial.workspace_dir), env=env, capture_output=True, text=True)
    if p.returncode != 0 and not p.stdout.strip():
        raise RuntimeError(f"agy failed (rc={p.returncode}):\n{p.stderr}")
    parsed = parse_agy_json(p.stdout)
    parsed["_returncode"] = p.returncode
    return parsed


def _resolve_trial_brain_dir(trial: sandbox.TrialSandbox, root_conv_id: str | None) -> Path | None:
    if root_conv_id:
        for cand in (trial.cli_brain_dir, trial.app_brain_dir):
            if transcript_scorer.transcript_path(cand, root_conv_id).exists():
                return cand
    active = trial.active_brain_dirs()
    return active[0] if active else trial.cli_brain_dir


def score_and_save(
    *,
    arm: str,
    task: dict[str, Any],
    repo: Path,
    out_dir: Path,
    conversation_id: str | None,
    brain_dir: Path | None,
    extra_ids: list[str] | None,
    include_turn2: bool,
    isolated_brain: bool = False,
    grading_dir: Path | None = None,
    cache_root: Path | None = None,
    isolation_audit: dict[str, Any] | None = None,
    cli_error: str | None = None,
    skip_grader: bool = False,
    also_write_legacy_flat: bool = False,
) -> dict[str, Any]:
    gtype = (task.get("grading") or {}).get("type", "bundled_hidden_tests")
    should_skip_grader = skip_grader or gtype == "none"

    quality = None
    if not should_skip_grader:
        quality = task_grader.grade_trial(
            task,
            workspace_dir=repo,
            grading_dir=grading_dir,
            cache_root=cache_root,
            include_turn2=include_turn2,
        )

    telemetry = None
    if conversation_id:
        try:
            telemetry = transcript_scorer.score_conversation_tree(
                brain_dir,
                conversation_id,
                extra_ids=extra_ids,
                harvest_all_in_brain=isolated_brain,
            )
        except FileNotFoundError:
            telemetry = None

    cost = telemetry["estimated_cost_usd"] if telemetry else None
    q_per_dollar = round(quality["pct"] / cost, 2) if (quality and cost and cost > 0) else None
    record = {
        "task_id": task["id"],
        "tier": task.get("tier", "custom"),
        "arm": arm,
        "repo": str(repo),
        "error": cli_error,
        "isolation": isolation_audit,
        "quality": quality,
        "telemetry": telemetry,
        "quality_per_dollar": q_per_dollar,
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"{task['id']}__{arm}.json"
    payload = json.dumps(record, indent=2) + "\n"
    out_file.write_text(payload, encoding="utf-8")

    if also_write_legacy_flat:
        RESULTS_DIR.mkdir(parents=True, exist_ok=True)
        (RESULTS_DIR / f"{arm}.json").write_text(payload, encoding="utf-8")

    lines = [f"[{task['id']} | {arm}] Saved result -> {out_file}"]
    if cli_error:
        lines.append(f"  CLI Error: {cli_error}")
    if quality:
        lines.append(f"  Quality:   {quality['score']}/{quality['max_score']} ({quality['pct']}%)")
    if telemetry:
        lines.append(
            f"  Tokens:    uncached={telemetry['uncached_input_tokens']:,} "
            f"cached={telemetry['cache_read_tokens']:,} ({telemetry['cache_hit_pct']}% hit) "
            f"out={telemetry['output_tokens']:,}"
        )
        lines.append(
            f"  Cost:      ${telemetry['estimated_cost_usd']:.4f} | "
            f"Quality/$: {q_per_dollar} | Wall: {telemetry['wall_seconds']}s | "
            f"Subagents: {telemetry['subagent_conversations']}"
        )
    _log("\n".join(lines))
    return record


def cmd_list_tasks(args: argparse.Namespace) -> int:
    manifest = load_tasks_manifest(Path(args.tasks_file).resolve())
    print("| Task ID | Tier | Lang | Turn 2 | Benchmark / Source |")
    print("|---|---|:---:|:---:|---|")
    for t in manifest.get("tasks", []):
        has_t2 = "yes" if (t.get("prompts") or {}).get("turn2") else "no"
        print(
            f"| `{t['id']}` | `{t.get('tier', '')}` | `{t.get('language', '')}` | "
            f"{has_t2} | {t.get('source_benchmark', t.get('title', ''))} |"
        )
    return 0


def _resolve_run_root(args: argparse.Namespace, run_id: str) -> tuple[Path, Path]:
    cache_root = (
        Path(args.cache_dir).expanduser().resolve()
        if getattr(args, "cache_dir", None)
        else sandbox.default_cache_root()
    )
    raw_sandbox_root = (
        Path(args.sandbox_root).expanduser().resolve()
        if getattr(args, "sandbox_root", None)
        else (cache_root / "runs")
    )
    validated_root = sandbox.validate_sandbox_root(
        raw_sandbox_root,
        allow_unsafe_root=getattr(args, "allow_tmp_sandbox", False),
    )
    return cache_root, validated_root / run_id


def cmd_prepare(args: argparse.Namespace) -> int:
    manifest = load_tasks_manifest(Path(args.tasks_file).resolve())
    tasks = select_tasks(args, manifest)
    arms = args.arms or list(ARMS)
    run_id = args.run_id or "prepared"
    cache_root, run_root = _resolve_run_root(args, run_id)

    agy_bin: str | None = None
    try:
        agy_bin = find_agy(args.agy_bin)
    except FileNotFoundError:
        pass

    plugin_bundle = None
    if "delegation-kit" in arms:
        plugin_bundle = sandbox.resolve_plugin_bundle(
            cache_root,
            plugin_dir=Path(args.plugin_dir) if args.plugin_dir else None,
            plugin_source=args.plugin_source,
            plugin_name=args.plugin_name,
        )

    for task in tasks:
        _log(f"[baseline] Preparing clean baseline for `{task['id']}` ...")
        baseline_dir = sandbox.prepare_task_baseline_template(
            task,
            cache_root,
            skip_setup=args.skip_setup,
            force_rebuild=args.force,
        )
        for arm in arms:
            trial = sandbox.prepare_trial_sandbox(
                run_root=run_root,
                run_id=run_id,
                task=task,
                arm=arm,
                baseline_dir=baseline_dir,
                plugin_bundle_dir=plugin_bundle,
                agy_bin=agy_bin,
                plugin_name=args.plugin_name,
                edk_preset=args.edk_preset,
                inherit_settings=args.inherit_settings,
                api_key_env=args.api_key_env,
                force=True,
            )
            _log(f"[ready] {task['id']} | {arm} -> {trial.workspace_dir} (isolated HOME: {trial.home_dir})")
    return 0


def _execute_single_trial(
    *,
    agy_bin: str,
    run_root: Path,
    run_id: str,
    out_dir: Path,
    cache_root: Path,
    task: dict[str, Any],
    arm: str,
    baseline_dir: Path,
    plugin_bundle: Path | None,
    available_models: set[str],
    args: argparse.Namespace,
    also_write_legacy_flat: bool,
) -> dict[str, Any]:
    trial = sandbox.prepare_trial_sandbox(
        run_root=run_root,
        run_id=run_id,
        task=task,
        arm=arm,
        baseline_dir=baseline_dir,
        plugin_bundle_dir=plugin_bundle,
        agy_bin=agy_bin,
        plugin_name=args.plugin_name,
        edk_preset=args.edk_preset,
        available_models=available_models,
        inherit_settings=args.inherit_settings,
        api_key_env=args.api_key_env,
        force=True,
    )

    prompts = task.get("prompts") or {}
    turn1_prompt = prompts["turn1"]
    turn2_prompt = prompts.get("turn2")

    if arm == "orchestrator":
        model = args.orchestrator_model
        t1_prompt = turn1_prompt
    elif arm == "swarm":
        model = args.base_model
        t1_prompt = "/swarm\n\n" + turn1_prompt
    else:
        model = args.base_model
        t1_prompt = turn1_prompt

    _log(f"[{task['id']} | {arm}] Starting Turn 1 (model={model}, sandbox={trial.workspace_dir}) ...")
    t1 = run_agy_turn(
        agy_bin,
        trial=trial,
        prompt=t1_prompt,
        model=model,
        timeout=args.timeout,
        api_key_env=args.api_key_env,
        edk_preset=args.edk_preset,
        enable_os_sandbox=not args.no_sandbox,
    )
    conv_id = t1.get("conversation_id")
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{task['id']}__{arm}_turn1_cli.json").write_text(
        json.dumps(t1, indent=2) + "\n", encoding="utf-8"
    )

    cli_error: str | None = None
    if t1.get("status") == "ERROR" or t1.get("error"):
        cli_error = str(t1.get("error") or f"Turn 1 status={t1.get('status')}")
    _log(
        f"[{task['id']} | {arm}] Turn 1 done: status={t1.get('status')} "
        f"conv={conv_id} dur={t1.get('duration_seconds', 0):.1f}s"
    )

    ran_turn2 = False
    if args.turn2 and turn2_prompt and conv_id and not cli_error:
        _log(f"[{task['id']} | {arm}] Running Turn 2 warm-reuse follow-up (resuming {conv_id}) ...")
        t2 = run_agy_turn(
            agy_bin,
            trial=trial,
            prompt=turn2_prompt,
            model=model,
            timeout=args.timeout,
            api_key_env=args.api_key_env,
            edk_preset=args.edk_preset,
            enable_os_sandbox=not args.no_sandbox,
            resume_id=conv_id,
        )
        (out_dir / f"{task['id']}__{arm}_turn2_cli.json").write_text(
            json.dumps(t2, indent=2) + "\n", encoding="utf-8"
        )
        if t2.get("status") == "ERROR" or t2.get("error"):
            cli_error = str(t2.get("error") or f"Turn 2 status={t2.get('status')}")
        ran_turn2 = True
        _log(
            f"[{task['id']} | {arm}] Turn 2 done: status={t2.get('status')} "
            f"dur={t2.get('duration_seconds', 0):.1f}s"
        )

    trial_brain = _resolve_trial_brain_dir(trial, conv_id)
    isolation_audit = {
        "sandbox_root": str(trial.root_dir),
        "isolated_home": str(trial.home_dir),
        "os_sandbox_flag": not args.no_sandbox,
        "no_server_flag": True,
        "api_key_authenticated": sandbox.resolve_cli_api_key(api_key_env=args.api_key_env) is not None,
        "enabled_plugins": [p["name"] for p in trial.plugin_audit if p.get("enabled")],
    }

    record = score_and_save(
        arm=arm,
        task=task,
        repo=trial.workspace_dir,
        out_dir=out_dir,
        conversation_id=conv_id,
        brain_dir=trial_brain,
        extra_ids=[],
        include_turn2=ran_turn2,
        isolated_brain=True,
        grading_dir=trial.grading_dir,
        cache_root=cache_root,
        isolation_audit=isolation_audit,
        cli_error=cli_error,
        skip_grader=args.skip_grader,
        also_write_legacy_flat=also_write_legacy_flat,
    )

    if args.cleanup_sandboxes:
        shutil.rmtree(trial.root_dir, ignore_errors=True)
    return record


def cmd_run(args: argparse.Namespace) -> int:
    agy_bin = find_agy(args.agy_bin)
    manifest = load_tasks_manifest(Path(args.tasks_file).resolve())
    tasks = select_tasks(args, manifest)
    arms = list(args.arms or ARMS)

    run_id = args.run_id or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    cache_root, run_root = _resolve_run_root(args, run_id)
    out_dir = RESULTS_DIR / run_id

    has_api_key = sandbox.resolve_cli_api_key(api_key_env=args.api_key_env) is not None
    available_models = query_available_models(
        agy_bin,
        api_key_env=args.api_key_env,
        inherit_settings=args.inherit_settings,
    )

    # Preflight orchestrator virtual model availability (e.g. direct Gemini API key mode)
    if (
        "orchestrator" in arms
        and available_models
        and args.orchestrator_model not in available_models
        and args.arms is None
    ):
        _log(
            f"[preflight] Skipping `orchestrator` arm: `{args.orchestrator_model}` is not served by the "
            "active model provider (`GEMINI_API_KEY` / `modelProvider=gemini`). "
            "Pass `--arms orchestrator --orchestrator-model <model>` to force a custom model."
        )
        arms = [a for a in arms if a != "orchestrator"]

    plugin_bundle = None
    if "delegation-kit" in arms:
        plugin_bundle = sandbox.resolve_plugin_bundle(
            cache_root,
            plugin_dir=Path(args.plugin_dir) if args.plugin_dir else None,
            plugin_source=args.plugin_source,
            plugin_name=args.plugin_name,
        )

    _log(f"Using agy:      {agy_bin} (--no-server {'--sandbox' if not args.no_sandbox else '--no-sandbox'})")
    _log(f"Auth mode:      {'GEMINI_API_KEY (modelProvider=gemini)' if has_api_key else 'Host OAuth seed'}")
    _log(f"Plugin bundle:  {plugin_bundle or '(not needed)'}")
    _log(f"Sandbox root:   {run_root} (0700 isolated HOME + workspace per trial)")
    _log(f"Tasks x Arms:   {len(tasks)} task(s) x {len(arms)} arm(s) | parallel workers={args.parallel}")

    # Stage 1: Prepare each task's clean baseline once before launching parallel arm workers
    baselines: dict[str, Path] = {}
    for task in tasks:
        _log(f"[baseline] Preparing `{task['id']}` ...")
        baselines[task["id"]] = sandbox.prepare_task_baseline_template(
            task,
            cache_root,
            skip_setup=args.skip_setup,
            force_rebuild=args.force_baseline,
        )

    # Stage 2: Execute all (task, arm) trials in parallel isolated sandboxes
    jobs = [(task, arm) for task in tasks for arm in arms]
    single_task = len(tasks) == 1
    failures: list[str] = []

    max_workers = max(1, min(int(args.parallel), len(jobs)))
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        fut_map = {
            pool.submit(
                _execute_single_trial,
                agy_bin=agy_bin,
                run_root=run_root,
                run_id=run_id,
                out_dir=out_dir,
                cache_root=cache_root,
                task=task,
                arm=arm,
                baseline_dir=baselines[task["id"]],
                plugin_bundle=plugin_bundle,
                available_models=available_models,
                args=args,
                also_write_legacy_flat=single_task,
            ): (task["id"], arm)
            for task, arm in jobs
        }
        for fut in as_completed(fut_map):
            tid, arm = fut_map[fut]
            try:
                rec = fut.result()
                if rec.get("error"):
                    failures.append(f"{tid}/{arm}: {rec['error']}")
            except Exception as exc:
                failures.append(f"{tid}/{arm}: {type(exc).__name__}: {exc}")
                _log(f"[ERROR] {tid} | {arm} failed: {type(exc).__name__}: {exc}")

    # Update `results/latest` pointer file for convenience
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    (RESULTS_DIR / "latest_run.txt").write_text(f"{run_id}\n", encoding="utf-8")

    print("\n==================== COMPARISON ====================")
    rc = render_comparison(out_dir)
    if failures:
        print(f"\nCompleted with {len(failures)} trial error(s):")
        for f in failures:
            print(f"  - {f}")
        return 1
    return rc


def cmd_score(args: argparse.Namespace) -> int:
    manifest = load_tasks_manifest(Path(args.tasks_file).resolve())
    by_id = {t["id"]: t for t in manifest.get("tasks", [])}
    task = by_id.get(args.task)
    if task is None:
        task = {
            "id": args.task,
            "tier": "custom",
            "grading": {"type": "none" if args.skip_grader else "bundled_hidden_tests"},
        }
    out_dir = RESULTS_DIR / args.run_id if args.run_id else RESULTS_DIR
    score_and_save(
        arm=args.arm,
        task=task,
        repo=Path(args.repo).resolve(),
        out_dir=out_dir,
        conversation_id=args.conversation_id,
        brain_dir=Path(args.brain_dir).resolve() if args.brain_dir else None,
        extra_ids=args.extra_id,
        include_turn2=args.turn2,
        isolated_brain=args.isolated_brain,
        skip_grader=args.skip_grader,
        also_write_legacy_flat=(args.run_id is None),
    )
    return 0


def _load_result_records(target_dir: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    if not target_dir.exists():
        return records
    for p in sorted(target_dir.glob("*.json")):
        if p.name.endswith("_cli.json"):
            continue
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict) and "arm" in data:
            data.setdefault("task_id", "bundled-jobqueue")
            records.append(data)
    return records


def _primary_cost_from_telemetry(t: dict[str, Any]) -> float | None:
    if not t:
        return None
    if "primary_tier_cost_usd" in t:
        return float(t["primary_tier_cost_usd"])
    by_m = t.get("by_model") or {}
    if not by_m:
        return None
    return round(
        sum(
            float(v.get("cost_usd", 0.0))
            for k, v in by_m.items()
            if not transcript_scorer.is_offload_tier_model(k)
        ),
        4,
    )


def render_comparison(results_subdir: Path | None = None) -> int:
    target_dir = results_subdir
    if target_dir is None:
        latest_ptr = RESULTS_DIR / "latest_run.txt"
        if latest_ptr.is_file():
            cand = RESULTS_DIR / latest_ptr.read_text(encoding="utf-8").strip()
            if cand.is_dir():
                target_dir = cand
        if target_dir is None:
            target_dir = RESULTS_DIR

    records = _load_result_records(target_dir)
    if not records and target_dir != RESULTS_DIR:
        records = _load_result_records(RESULTS_DIR)
    if not records:
        print("No result JSON files found. Run `run_eval.py run` or `run_eval.py score` first.")
        return 1

    by_task: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        by_task[r.get("task_id", "bundled-jobqueue")].append(r)

    arm_order = {a: i for i, a in enumerate(ARMS)}

    for tid, task_records in by_task.items():
        task_records.sort(key=lambda r: arm_order.get(r["arm"], 99))
        if len(by_task) > 1:
            print(f"\n### Task: `{tid}`\n")

        has_bundled_cats = any(
            "concurrency" in ((r.get("quality") or {}).get("by_category") or {})
            for r in task_records
        )
        has_web_cats = any(
            "tailwind_ui" in ((r.get("quality") or {}).get("by_category") or {})
            for r in task_records
        )
        if has_bundled_cats:
            print(
                "| Arm | Quality | Security | Concurrency | Reliability | Uncached In | Cache Hit | Output Tok | Primary $ | Total $ | Q / $ | Subagents | Wall (s) |\n"
                "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"
            )
            for r in task_records:
                q = r.get("quality")
                cats = q["by_category"] if q else {}
                t = r.get("telemetry") or {}
                pcost = _primary_cost_from_telemetry(t)
                q_str = f"**{q['score']}/{q['max_score']} ({q['pct']}%)**" if q else ("ERR" if r.get("error") else "—")
                sec = f"{cats.get('security', {}).get('earned', 0)}/{cats.get('security', {}).get('max', 0)}" if q else "—"
                con = f"{cats.get('concurrency', {}).get('earned', 0)}/{cats.get('concurrency', {}).get('max', 0)}" if q else "—"
                rel = f"{cats.get('reliability', {}).get('earned', 0)}/{cats.get('reliability', {}).get('max', 0)}" if q else "—"
                unc = f"{t['uncached_input_tokens']:,}" if t else "—"
                hit = f"{t['cache_hit_pct']}%" if t else "—"
                out = f"{t['output_tokens']:,}" if t else "—"
                p_str = f"${pcost:.3f}" if pcost is not None else "—"
                cost = f"${t['estimated_cost_usd']:.3f}" if t else "—"
                qpd = f"{r['quality_per_dollar']:.1f}" if r.get("quality_per_dollar") else "—"
                subs = str(t["subagent_conversations"]) if t else "—"
                wall = f"{t['wall_seconds']}s" if t else "—"
                print(
                    f"| `{r['arm']}` | {q_str} | {sec} | {con} | {rel} | "
                    f"{unc} | {hit} | {out} | {p_str} | {cost} | {qpd} | {subs} | {wall} |"
                )
        elif has_web_cats:
            print(
                "| Arm | Quality | Security | HTML/ARIA | Tailwind UI | State/Hyg | Uncached In | Cache Hit | Output Tok | Primary $ | Total $ | Q / $ | Subagents | Wall (s) |\n"
                "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"
            )
            for r in task_records:
                q = r.get("quality")
                cats = q["by_category"] if q else {}
                t = r.get("telemetry") or {}
                pcost = _primary_cost_from_telemetry(t)
                q_str = f"**{q['score']}/{q['max_score']} ({q['pct']}%)**" if q else ("ERR" if r.get("error") else "—")
                sec = f"{cats.get('security', {}).get('earned', 0)}/{cats.get('security', {}).get('max', 0)}" if q else "—"
                a11y = f"{cats.get('a11y_html', {}).get('earned', 0)}/{cats.get('a11y_html', {}).get('max', 0)}" if q else "—"
                tw = f"{cats.get('tailwind_ui', {}).get('earned', 0)}/{cats.get('tailwind_ui', {}).get('max', 0)}" if q else "—"
                st = f"{cats.get('state_hygiene', {}).get('earned', 0)}/{cats.get('state_hygiene', {}).get('max', 0)}" if q else "—"
                unc = f"{t['uncached_input_tokens']:,}" if t else "—"
                hit = f"{t['cache_hit_pct']}%" if t else "—"
                out = f"{t['output_tokens']:,}" if t else "—"
                p_str = f"${pcost:.3f}" if pcost is not None else "—"
                cost = f"${t['estimated_cost_usd']:.3f}" if t else "—"
                qpd = f"{r['quality_per_dollar']:.1f}" if r.get("quality_per_dollar") else "—"
                subs = str(t["subagent_conversations"]) if t else "—"
                wall = f"{t['wall_seconds']}s" if t else "—"
                print(
                    f"| `{r['arm']}` | {q_str} | {sec} | {a11y} | {tw} | {st} | "
                    f"{unc} | {hit} | {out} | {p_str} | {cost} | {qpd} | {subs} | {wall} |"
                )
        else:
            print(
                "| Arm | Quality | F2P | P2P | Hygiene | Uncached In | Cache Hit | Output Tok | Primary $ | Total $ | Q / $ | Subagents | Wall (s) |\n"
                "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"
            )
            for r in task_records:
                q = r.get("quality")
                cats = q["by_category"] if q else {}
                t = r.get("telemetry") or {}
                pcost = _primary_cost_from_telemetry(t)
                q_str = f"**{q['score']}/{q['max_score']} ({q['pct']}%)**" if q else ("ERR" if r.get("error") else "—")
                f2p = f"{cats.get('fail_to_pass', {}).get('earned', 0)}/{cats.get('fail_to_pass', {}).get('max', 0)}" if q else "—"
                p2p = f"{cats.get('pass_to_pass', {}).get('earned', 0)}/{cats.get('pass_to_pass', {}).get('max', 0)}" if q else "—"
                hyg = f"{cats.get('hygiene', {}).get('earned', 0)}/{cats.get('hygiene', {}).get('max', 0)}" if q else "—"
                unc = f"{t['uncached_input_tokens']:,}" if t else "—"
                hit = f"{t['cache_hit_pct']}%" if t else "—"
                out = f"{t['output_tokens']:,}" if t else "—"
                p_str = f"${pcost:.3f}" if pcost is not None else "—"
                cost = f"${t['estimated_cost_usd']:.3f}" if t else "—"
                qpd = f"{r['quality_per_dollar']:.1f}" if r.get("quality_per_dollar") else "—"
                subs = str(t["subagent_conversations"]) if t else "—"
                wall = f"{t['wall_seconds']}s" if t else "—"
                print(
                    f"| `{r['arm']}` | {q_str} | {f2p} | {p2p} | {hyg} | "
                    f"{unc} | {hit} | {out} | {p_str} | {cost} | {qpd} | {subs} | {wall} |"
                )

    if len(by_task) > 1:
        print("\n### Aggregate Across Tasks\n")
        print(
            "| Arm | Tasks | Mean Quality | Total Uncached In | Total Output Tok | Primary Tier $ | Total Cost | Mean Q / $ | Mean Subagents | Mean Wall (s) |\n"
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"
        )
        by_arm: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r in records:
            by_arm[r["arm"]].append(r)
        for arm in sorted(by_arm, key=lambda a: arm_order.get(a, 99)):
            arm_recs = by_arm[arm]
            q_pcts = [r["quality"]["pct"] for r in arm_recs if r.get("quality")]
            t_recs = [r["telemetry"] for r in arm_recs if r.get("telemetry")]
            mean_q = f"**{sum(q_pcts) / len(q_pcts):.1f}%**" if q_pcts else "—"
            tot_unc = sum(t["uncached_input_tokens"] for t in t_recs)
            tot_out = sum(t["output_tokens"] for t in t_recs)
            tot_pcost = sum((_primary_cost_from_telemetry(t) or 0.0) for t in t_recs)
            tot_cost = sum(t["estimated_cost_usd"] for t in t_recs)
            mean_qpd = (
                f"{(sum(q_pcts) / len(q_pcts)) / (tot_cost / len(t_recs)):.1f}"
                if (q_pcts and t_recs and tot_cost > 0)
                else "—"
            )
            mean_subs = f"{sum(t['subagent_conversations'] for t in t_recs) / len(t_recs):.1f}" if t_recs else "—"
            mean_wall = f"{sum(t['wall_seconds'] for t in t_recs) / len(t_recs):.1f}s" if t_recs else "—"
            print(
                f"| `{arm}` | {len(arm_recs)} | {mean_q} | "
                f"{f'{tot_unc:,}' if t_recs else '—'} | "
                f"{f'{tot_out:,}' if t_recs else '—'} | "
                f"{f'${tot_pcost:.3f}' if t_recs else '—'} | "
                f"{f'${tot_cost:.3f}' if t_recs else '—'} | "
                f"{mean_qpd} | {mean_subs} | {mean_wall} |"
            )
    return 0


def cmd_compare(args: argparse.Namespace) -> int:
    target = (RESULTS_DIR / args.run_id) if getattr(args, "run_id", None) else None
    return render_comparison(target)


def _add_task_selection_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument("--tasks-file", default=str(DEFAULT_TASKS_FILE), help="Path to tasks.json manifest")
    p.add_argument("--tasks", nargs="*", help="Task ID(s) from tasks.json to run (default: manifest default_suite)")
    p.add_argument("--tier", dest="tiers", action="append", help="Select all tasks in tier (repeatable)")
    p.add_argument("--all-tasks", action="store_true", help="Run every task in tasks.json")
    p.add_argument("--benchmark-repo", default=None, help="Ad-hoc override: path to a single local template repo")
    p.add_argument("--prompts-file", default=None, help="Ad-hoc override: JSON file with turn1/turn2 prompts")


def _add_sandbox_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument("--run-id", default=None, help="Run identifier for sandbox & results subdirectories")
    p.add_argument("--cache-dir", default=None, help="Off-sandbox cache dir (default: ~/.cache/edk-eval)")
    p.add_argument("--sandbox-root", default=None, help="Parent directory for isolated trial sandboxes")
    p.add_argument("--allow-tmp-sandbox", action="store_true", help="Allow placing sandboxes inside /tmp (for CI/testing)")
    p.add_argument("--plugin-dir", default=None, help="Local path to efficient-delegation-kit directory")
    p.add_argument("--plugin-source", default=DEFAULT_PLUGIN_SOURCE, help="Git URL or path if plugin-dir not provided")
    p.add_argument("--plugin-name", default=DEFAULT_PLUGIN_NAME, help="Plugin manifest name")
    p.add_argument("--edk-preset", default=None, help="Optional EDK preset override for delegation-kit arm")
    p.add_argument("--api-key-env", default="GEMINI_API_KEY", help="Env var holding Gemini API key (default: GEMINI_API_KEY)")
    p.add_argument("--inherit-settings", action="store_true", help="Copy host antigravity-cli/settings.json into isolated HOME")
    p.add_argument("--skip-setup", action="store_true", help="Skip task setup_cmd when preparing git baselines")
    p.add_argument("--agy-bin", default=None, help="Path to agy binary (auto-detected if omitted)")


def main() -> int:
    parser = argparse.ArgumentParser(description="Hermetic, parallelized 4-arm evaluation harness")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list-tasks", help="List available benchmark tasks and tiers")
    p_list.add_argument("--tasks-file", default=str(DEFAULT_TASKS_FILE), help="Path to tasks.json manifest")
    p_list.set_defaults(func=cmd_list_tasks)

    p_prep = sub.add_parser("prepare", help="Create isolated off-repo trial sandboxes")
    p_prep.add_argument("--arms", nargs="*", choices=ARMS, help="Subset of arms to prepare")
    p_prep.add_argument("--force", action="store_true", help="Rebuild cached baseline templates")
    _add_task_selection_flags(p_prep)
    _add_sandbox_flags(p_prep)
    p_prep.set_defaults(func=cmd_prepare)

    p_run = sub.add_parser("run", help="Run (task x arm) matrix in parallel isolated sandboxes, grade, and compare")
    p_run.add_argument("--arms", nargs="*", choices=ARMS, help="Arms to run (default: all supported arms)")
    p_run.add_argument("--parallel", "-j", type=int, default=4, help="Max concurrent trial sandboxes (default: 4)")
    p_run.add_argument("--base-model", default="gemini-4-neon-high", help="Model for default/swarm/delegation-kit")
    p_run.add_argument("--orchestrator-model", default="gemini-pro-orchestrator-neon", help="Model for orchestrator arm")
    p_run.add_argument("--timeout", default="15m", help="Per-turn agy --print-timeout (default: 15m)")
    p_run.add_argument("--turn2", action="store_true", help="Run Turn 2 warm-reuse follow-up via --resume when defined")
    p_run.add_argument("--skip-grader", action="store_true", help="Skip deterministic test grading (telemetry only)")
    p_run.add_argument("--no-sandbox", action="store_true", help="Omit --sandbox flag on agy CLI subprocesses")
    p_run.add_argument("--cleanup-sandboxes", action="store_true", help="Delete trial sandboxes after scoring")
    p_run.add_argument("--force", "--force-baseline", dest="force_baseline", action="store_true", help="Force rebuild of baseline templates")
    _add_task_selection_flags(p_run)
    _add_sandbox_flags(p_run)
    p_run.set_defaults(func=cmd_run)

    p_score = sub.add_parser("score", help="Grade a trial checkout in an isolated subprocess + transcript tree")
    p_score.add_argument("--arm", required=True, help="Arm label (default, orchestrator, swarm, delegation-kit)")
    p_score.add_argument("--task", default="bundled-jobqueue", help="Task ID in tasks.json (default: bundled-jobqueue)")
    p_score.add_argument("--tasks-file", default=str(DEFAULT_TASKS_FILE), help="Path to tasks.json manifest")
    p_score.add_argument("--run-id", default=None, help="Optional run subdirectory under results/")
    p_score.add_argument("--repo", required=True, help="Path to completed trial workspace")
    p_score.add_argument("--conversation-id", help="Root Antigravity conversation UUID")
    p_score.add_argument("--extra-id", action="append", default=[], help="Extra child/swarm conversation UUIDs")
    p_score.add_argument("--brain-dir", default=None, help="Override brain dir")
    p_score.add_argument("--isolated-brain", action="store_true", help="Harvest every conversation inside --brain-dir")
    p_score.add_argument("--turn2", action="store_true", help="Include Turn-2 grading checks")
    p_score.add_argument("--skip-grader", action="store_true", help="Score transcript telemetry only")
    p_score.set_defaults(func=cmd_score)

    p_cmp = sub.add_parser("compare", help="Print Markdown comparison table across scored arms")
    p_cmp.add_argument("--run-id", default=None, help="Specific run ID under results/ (defaults to latest run)")
    p_cmp.set_defaults(func=cmd_compare)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
