#!/usr/bin/env python3
"""4-arm evaluation harness for Efficient Delegation Kit (and custom benchmarks).

Subcommands:
  prepare   Create clean git-isolated trial workspaces for selected arms
  run       Install/toggle plugin, run arms via `agy -p`, grade, and compare
  score     Grade a completed trial (hidden tests + transcript telemetry)
  compare   Render a side-by-side Markdown comparison table across arms
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BENCHMARK_REPO = ROOT / "benchmark_repo"
DEFAULT_PROMPTS_FILE = ROOT / "eval" / "prompts.json"
DEFAULT_PLUGIN_SOURCE = "https://github.com/olajidechris/efficient-delegation-kit"
DEFAULT_PLUGIN_NAME = "efficient-delegation-kit"
TRIALS_DIR = ROOT / "trials"
RESULTS_DIR = ROOT / "results"
ARMS = ("default", "orchestrator", "swarm", "delegation-kit")

sys.path.insert(0, str(ROOT / "eval"))
import generate_logs  # noqa: E402
import hidden_tests  # noqa: E402
import transcript_scorer  # noqa: E402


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


def get_plugin_states(agy_bin: str) -> dict[str, bool]:
    p = subprocess.run([agy_bin, "plugin", "list", "--json"], capture_output=True, text=True, check=True)
    items = json.loads(p.stdout)
    return {item["name"]: bool(item.get("enabled", False)) for item in items if isinstance(item, dict) and "name" in item}


def set_plugin_enabled(agy_bin: str, name: str, enabled: bool) -> None:
    verb = "enable" if enabled else "disable"
    subprocess.run([agy_bin, "plugin", verb, name], capture_output=True, text=True, check=False)


def ensure_plugin_installed(agy_bin: str, plugin_name: str, plugin_source: str) -> bool:
    """Ensure `plugin_name` is installed; installs from `plugin_source` if missing.
    Returns True if installed freshly by this run.
    """
    states = get_plugin_states(agy_bin)
    if plugin_name in states:
        return False
    print(f"Installing plugin `{plugin_name}` from {plugin_source} ...")
    p = subprocess.run([agy_bin, "plugin", "install", plugin_source], capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"Failed to install plugin from {plugin_source}:\n{p.stdout}\n{p.stderr}")
    return True


def prepare_arm(arm: str, benchmark_repo: Path, force: bool) -> Path:
    TRIALS_DIR.mkdir(parents=True, exist_ok=True)
    dest = TRIALS_DIR / arm
    if dest.exists():
        if not force:
            print(f"[skip] {dest} already exists (pass --force to reset)")
            return dest
        shutil.rmtree(dest)
    shutil.copytree(benchmark_repo, dest, ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc"))

    # Generate the deterministic 1.8 MB incident log for the bundled benchmark if absent
    if benchmark_repo.resolve() == DEFAULT_BENCHMARK_REPO.resolve():
        log_file = dest / "logs" / "prod_incidents.jsonl"
        if not log_file.exists():
            generate_logs.generate_incident_log(log_file)

    subprocess.run(["git", "init", "-b", "main"], cwd=str(dest), check=True, capture_output=True)
    subprocess.run(["git", "add", "-A"], cwd=str(dest), check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", f"Baseline snapshot for arm: {arm}"],
        cwd=str(dest),
        check=True,
        capture_output=True,
    )
    print(f"[ready] {dest}")
    return dest


def cmd_prepare(args: argparse.Namespace) -> int:
    bench = Path(args.benchmark_repo).resolve()
    for arm in (args.arms or list(ARMS)):
        prepare_arm(arm, bench, force=args.force)
    return 0


def parse_agy_json(stdout: str) -> dict:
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
    cwd: Path,
    prompt: str,
    model: str,
    timeout: str,
    resume_id: str | None = None,
) -> dict:
    cmd = [
        agy_bin,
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
    if resume_id:
        cmd.extend(["--resume", resume_id])
    p = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True)
    if p.returncode != 0 and not p.stdout.strip():
        raise RuntimeError(f"agy failed (rc={p.returncode}):\n{p.stderr}")
    return parse_agy_json(p.stdout)


def score_and_save(
    arm: str,
    repo: Path,
    conversation_id: str | None,
    brain_dir: Path | None,
    extra_ids: list[str] | None,
    include_turn2: bool,
    skip_grader: bool = False,
) -> dict:
    quality = None if skip_grader else hidden_tests.run_checks(repo, include_turn2=include_turn2)
    telemetry = None
    if conversation_id:
        telemetry = transcript_scorer.score_conversation_tree(
            brain_dir,
            conversation_id,
            extra_ids=extra_ids,
        )

    cost = telemetry["estimated_cost_usd"] if telemetry else None
    q_per_dollar = round(quality["pct"] / cost, 2) if (quality and cost and cost > 0) else None
    record = {
        "arm": arm,
        "repo": str(repo),
        "quality": quality,
        "telemetry": telemetry,
        "quality_per_dollar": q_per_dollar,
    }

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out_file = RESULTS_DIR / f"{arm}.json"
    out_file.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")

    print(f"Saved result to {out_file}")
    if quality:
        print(f"  Quality: {quality['score']}/{quality['max_score']} ({quality['pct']}%)")
    if telemetry:
        print(
            f"  Tokens:  uncached={telemetry['uncached_input_tokens']:,} "
            f"cached={telemetry['cache_read_tokens']:,} ({telemetry['cache_hit_pct']}% hit) "
            f"out={telemetry['output_tokens']:,}"
        )
        print(
            f"  Cost:    ${telemetry['estimated_cost_usd']:.4f} | "
            f"Quality/$: {q_per_dollar} | Wall: {telemetry['wall_seconds']}s | "
            f"Subagents: {telemetry['subagent_conversations']}"
        )
    return record


def cmd_run(args: argparse.Namespace) -> int:
    agy_bin = find_agy(args.agy_bin)
    arms = args.arms or list(ARMS)
    bench = Path(args.benchmark_repo).resolve()
    prompts = json.loads(Path(args.prompts_file).read_text(encoding="utf-8"))
    turn1_prompt = prompts["turn1"]
    turn2_prompt = prompts.get("turn2")

    orig_states = get_plugin_states(agy_bin)
    plugin_name = args.plugin_name
    installed_fresh = False

    if "delegation-kit" in arms:
        installed_fresh = ensure_plugin_installed(agy_bin, plugin_name, args.plugin_source)

    print(f"Using agy: {agy_bin}")
    print(f"Plugin:    {plugin_name} (source={args.plugin_source}, installed_fresh={installed_fresh})")

    try:
        for arm in arms:
            print(f"\n==================== ARM: {arm} ====================")
            repo = prepare_arm(arm, bench, force=args.force)

            if arm == "delegation-kit":
                set_plugin_enabled(agy_bin, plugin_name, True)
                set_plugin_enabled(agy_bin, "swarm", False)
                model = args.base_model
                t1_prompt = turn1_prompt
            elif arm == "orchestrator":
                set_plugin_enabled(agy_bin, plugin_name, False)
                set_plugin_enabled(agy_bin, "swarm", False)
                model = args.orchestrator_model
                t1_prompt = turn1_prompt
            elif arm == "swarm":
                set_plugin_enabled(agy_bin, plugin_name, False)
                set_plugin_enabled(agy_bin, "swarm", True)
                model = args.base_model
                t1_prompt = "/swarm\n\n" + turn1_prompt
            else:  # default
                set_plugin_enabled(agy_bin, plugin_name, False)
                set_plugin_enabled(agy_bin, "swarm", False)
                model = args.base_model
                t1_prompt = turn1_prompt

            print(f"[{arm}] Running Turn 1 (model={model})...")
            t1 = run_agy_turn(agy_bin, repo, t1_prompt, model=model, timeout=args.timeout)
            conv_id = t1.get("conversation_id")
            RESULTS_DIR.mkdir(parents=True, exist_ok=True)
            (RESULTS_DIR / f"{arm}_turn1_cli.json").write_text(json.dumps(t1, indent=2) + "\n", encoding="utf-8")
            print(f"[{arm}] Turn 1 done: status={t1.get('status')} conv={conv_id} dur={t1.get('duration_seconds', 0):.1f}s")

            if args.turn2 and turn2_prompt and conv_id:
                print(f"[{arm}] Running Turn 2 warm-reuse follow-up (resuming {conv_id})...")
                t2 = run_agy_turn(agy_bin, repo, turn2_prompt, model=model, timeout=args.timeout, resume_id=conv_id)
                (RESULTS_DIR / f"{arm}_turn2_cli.json").write_text(json.dumps(t2, indent=2) + "\n", encoding="utf-8")
                print(f"[{arm}] Turn 2 done: status={t2.get('status')} dur={t2.get('duration_seconds', 0):.1f}s")

            score_and_save(
                arm=arm,
                repo=repo,
                conversation_id=conv_id,
                brain_dir=Path(args.brain_dir) if args.brain_dir else None,
                extra_ids=[],
                include_turn2=args.turn2,
                skip_grader=args.skip_grader,
            )
    finally:
        print("\nRestoring original plugin states...")
        if plugin_name in orig_states:
            set_plugin_enabled(agy_bin, plugin_name, orig_states[plugin_name])
        elif installed_fresh and args.cleanup_plugin:
            subprocess.run([agy_bin, "plugin", "uninstall", plugin_name], capture_output=True, text=True, check=False)
        if "swarm" in orig_states:
            set_plugin_enabled(agy_bin, "swarm", orig_states["swarm"])

    print("\n==================== COMPARISON ====================")
    return cmd_compare(args)


def cmd_score(args: argparse.Namespace) -> int:
    score_and_save(
        arm=args.arm,
        repo=Path(args.repo).resolve(),
        conversation_id=args.conversation_id,
        brain_dir=Path(args.brain_dir) if args.brain_dir else None,
        extra_ids=args.extra_id,
        include_turn2=args.turn2,
        skip_grader=args.skip_grader,
    )
    return 0


def cmd_compare(_args: argparse.Namespace) -> int:
    if not RESULTS_DIR.exists():
        print("No results found yet. Run `run_eval.py run` or `run_eval.py score` first.")
        return 1

    records = []
    for p in sorted(RESULTS_DIR.glob("*.json")):
        if p.name.endswith("_cli.json"):
            continue
        records.append(json.loads(p.read_text(encoding="utf-8")))
    if not records:
        print("No result JSON files found.")
        return 1

    header = (
        "| Arm | Quality | Security | Concurrency | Reliability | Uncached In | Cache Hit | Output Tok | Est. Cost | Q / $ | Subagents | Wall (s) |\n"
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"
    )
    print(header)
    for r in records:
        q = r.get("quality")
        cats = q["by_category"] if q else {}
        t = r.get("telemetry") or {}
        q_str = f"**{q['score']}/{q['max_score']} ({q['pct']}%)**" if q else "—"
        sec = f"{cats.get('security', {}).get('earned', 0)}/{cats.get('security', {}).get('max', 0)}" if q else "—"
        con = f"{cats.get('concurrency', {}).get('earned', 0)}/{cats.get('concurrency', {}).get('max', 0)}" if q else "—"
        rel = f"{cats.get('reliability', {}).get('earned', 0)}/{cats.get('reliability', {}).get('max', 0)}" if q else "—"
        unc = f"{t['uncached_input_tokens']:,}" if t else "—"
        hit = f"{t['cache_hit_pct']}%" if t else "—"
        out = f"{t['output_tokens']:,}" if t else "—"
        cost = f"${t['estimated_cost_usd']:.3f}" if t else "—"
        qpd = f"{r['quality_per_dollar']:.1f}" if r.get("quality_per_dollar") else "—"
        subs = str(t["subagent_conversations"]) if t else "—"
        wall = f"{t['wall_seconds']}s" if t else "—"
        print(
            f"| `{r['arm']}` | {q_str} | {sec} | {con} | {rel} | "
            f"{unc} | {hit} | {out} | {cost} | {qpd} | {subs} | {wall} |"
        )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Efficient Delegation Kit 4-arm evaluation harness")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_prep = sub.add_parser("prepare", help="Create fresh git-isolated trial workspaces")
    p_prep.add_argument("--arms", nargs="*", help="Subset of arms to prepare")
    p_prep.add_argument("--benchmark-repo", default=str(DEFAULT_BENCHMARK_REPO), help="Path to template repo")
    p_prep.add_argument("--force", action="store_true", help="Overwrite existing trial workspaces")
    p_prep.set_defaults(func=cmd_prepare)

    p_run = sub.add_parser("run", help="Run arms end-to-end via `agy -p`, grade, and compare")
    p_run.add_argument("--arms", nargs="*", choices=ARMS, help="Arms to run (default: all 4)")
    p_run.add_argument("--benchmark-repo", default=str(DEFAULT_BENCHMARK_REPO), help="Path to template repo")
    p_run.add_argument("--prompts-file", default=str(DEFAULT_PROMPTS_FILE), help="JSON file with turn1/turn2 prompts")
    p_run.add_argument("--base-model", default="gemini-4-neon-high", help="Model for default/swarm/delegation-kit")
    p_run.add_argument("--orchestrator-model", default="gemini-pro-orchestrator-neon", help="Model for orchestrator arm")
    p_run.add_argument("--plugin-name", default=DEFAULT_PLUGIN_NAME, help="Plugin name to toggle for delegation-kit arm")
    p_run.add_argument("--plugin-source", default=DEFAULT_PLUGIN_SOURCE, help="Plugin install target if not installed")
    p_run.add_argument("--cleanup-plugin", action="store_true", help="Uninstall plugin if it was installed by this run")
    p_run.add_argument("--timeout", default="15m", help="Per-turn agy --print-timeout (default: 15m)")
    p_run.add_argument("--turn2", action="store_true", help="Also run Turn 2 warm-reuse follow-up via --resume")
    p_run.add_argument("--skip-grader", action="store_true", help="Skip bundled hidden_tests.py (use for custom repos)")
    p_run.add_argument("--force", action="store_true", help="Reset trial workspaces before running")
    p_run.add_argument("--agy-bin", default=None, help="Path to agy binary (auto-detected if omitted)")
    p_run.add_argument("--brain-dir", default=None, help="Override brain dir (auto-detected if omitted)")
    p_run.set_defaults(func=cmd_run)

    p_score = sub.add_parser("score", help="Grade a trial checkout + Antigravity transcript tree")
    p_score.add_argument("--arm", required=True, help="Arm label (e.g., default, orchestrator, swarm, delegation-kit)")
    p_score.add_argument("--repo", required=True, help="Path to completed trial repo")
    p_score.add_argument("--conversation-id", help="Root Antigravity conversation UUID")
    p_score.add_argument("--extra-id", action="append", default=[], help="Extra child/swarm conversation UUIDs if not auto-linked")
    p_score.add_argument("--brain-dir", default=None, help="Override brain dir (auto-detected if omitted)")
    p_score.add_argument("--turn2", action="store_true", help="Include Turn-2 batch_cancel grading")
    p_score.add_argument("--skip-grader", action="store_true", help="Score transcript telemetry only")
    p_score.set_defaults(func=cmd_score)

    p_cmp = sub.add_parser("compare", help="Print Markdown comparison table across scored arms")
    p_cmp.set_defaults(func=cmd_compare)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
