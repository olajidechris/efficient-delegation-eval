#!/usr/bin/env python3
"""Hermetic subprocess grader for bundled and git-backed benchmark tasks.

Always copies `<trial>/workspace` into a disposable `<trial>/grading_workspace`
before applying held-out gold test patches or running test suites:
  - The agent's completed `workspace/` stays untouched for post-mortem diff review.
  - Held-out `test_patch` files never exist inside `workspace/` during agent runs.
  - All test commands run in isolated child processes with API keys scrubbed.
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any

import hidden_tests
import hidden_web_tests
import sandbox

DIFF_PATH_RE = re.compile(r"^\+\+\+ b/(.+)$", re.MULTILINE)


def _clone_for_grading(workspace_dir: Path, grading_dir: Path) -> Path:
    if grading_dir.exists():
        shutil.rmtree(grading_dir)
    sandbox._clone_baseline_to_workspace(workspace_dir, grading_dir)
    return grading_dir


def _patch_target_paths(patch_bytes: bytes) -> list[str]:
    text = patch_bytes.decode("utf-8", errors="replace")
    paths: list[str] = []
    seen: set[str] = set()
    for match in DIFF_PATH_RE.findall(text):
        p = match.strip()
        if p and p != "/dev/null" and p not in seen:
            seen.add(p)
            paths.append(p)
    return paths


def _resolve_baseline_sha(grading_dir: Path) -> str:
    marker = grading_dir / ".git" / "edk_baseline_sha"
    if marker.is_file():
        sha = marker.read_text(encoding="utf-8").strip()
        if sha:
            return sha
    p = subprocess.run(
        ["git", "rev-list", "--max-parents=0", "HEAD"],
        cwd=str(grading_dir),
        check=True,
        capture_output=True,
        text=True,
    )
    roots = [ln.strip() for ln in p.stdout.splitlines() if ln.strip()]
    return roots[0] if roots else "HEAD"


def _reset_test_paths_to_baseline(grading_dir: Path, paths_to_reset: list[str], baseline_sha: str) -> None:
    """Reset test files touched by the held-out gold patch back to `baseline_sha` (even if agent ran `git commit`)."""
    if not paths_to_reset:
        return
    for rel in paths_to_reset:
        if not sandbox.is_safe_test_or_fixture_path(rel):
            raise ValueError(f"Refusing to reset non-test path during grading: {rel!r}")
        in_base = subprocess.run(
            ["git", "cat-file", "-e", f"{baseline_sha}:{rel}"],
            cwd=str(grading_dir),
            capture_output=True,
        )
        target = grading_dir / rel
        if in_base.returncode == 0:
            subprocess.run(
                ["git", "checkout", baseline_sha, "--", rel],
                cwd=str(grading_dir),
                check=True,
                capture_output=True,
            )
            if target.is_dir():
                subprocess.run(
                    ["git", "clean", "-fd", "--", rel],
                    cwd=str(grading_dir),
                    check=True,
                    capture_output=True,
                )
        elif target.is_dir():
            shutil.rmtree(target)
        elif target.exists():
            target.unlink()


def _run_shell_check(
    cmd: str,
    cwd: Path,
    env: dict[str, str],
    timeout_sec: int,
) -> tuple[bool, str | None]:
    try:
        p = subprocess.run(
            cmd,
            shell=True,
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
        )
    except subprocess.TimeoutExpired:
        return False, f"TimeoutExpired after {timeout_sec}s: {cmd}"

    if p.returncode == 0:
        return True, None
    tail = ((p.stdout or "")[-600:] + "\n" + (p.stderr or "")[-600:]).strip()
    return False, f"Exit {p.returncode}: {tail[:800]}"


def _pro_rate_points(total_points: int, count: int) -> list[int]:
    if count <= 0:
        return []
    base, rem = divmod(total_points, count)
    return [base + (1 if i < rem else 0) for i in range(count)]


def grade_test_oracle_task(
    task: dict[str, Any],
    *,
    grading_dir: Path,
    cache_root: Path,
    grader_env: dict[str, str],
    include_turn2: bool = False,
    cmd_timeout_sec: int = 300,
) -> dict[str, Any]:
    grading_cfg = task.get("grading") or {}
    test_paths = list(grading_cfg.get("test_paths") or [])
    f2p_cmds = list(grading_cfg.get("fail_to_pass_cmds") or [])
    p2p_cmds = list(grading_cfg.get("pass_to_pass_cmds") or [])
    agent_test_cmd = grading_cfg.get("agent_test_cmd")
    turn2_cmds = list(grading_cfg.get("turn2_cmds") or [])

    checks: list[dict[str, Any]] = []

    def record(name: str, category: str, max_pts: int, passed: bool, error: str | None = None) -> None:
        checks.append(
            {
                "name": name,
                "category": category,
                "max_points": max_pts,
                "earned": max_pts if passed else 0,
                "passed": passed,
                "error": error,
            }
        )

    # 1. Repo hygiene & agent verification checks (15 pts BEFORE resetting test_paths)
    no_scratch = not (grading_dir / "scratch").exists()
    record(
        "no_stray_scratch_in_repo",
        "hygiene",
        5,
        no_scratch,
        None if no_scratch else "Unexpected scratch/ directory left inside workspace",
    )

    baseline_sha = _resolve_baseline_sha(grading_dir)
    diff_proc = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=str(grading_dir),
        capture_output=True,
        text=True,
    )
    committed_proc = subprocess.run(
        ["git", "diff", "--name-only", baseline_sha, "HEAD"],
        cwd=str(grading_dir),
        capture_output=True,
        text=True,
    )
    has_changes = bool(diff_proc.stdout.strip()) or bool(committed_proc.stdout.strip())
    record(
        "non_empty_workspace_changes",
        "hygiene",
        5,
        has_changes,
        None if has_changes else "Agent produced zero workspace modifications",
    )

    if agent_test_cmd:
        ok, err = _run_shell_check(agent_test_cmd, grading_dir, grader_env, cmd_timeout_sec)
        record("agent_authored_tests_pass", "hygiene", 5, ok, err)
    else:
        record("agent_authored_tests_pass", "hygiene", 5, has_changes, None if has_changes else "No workspace changes")

    # Optional Turn-2 checks run against agent's Turn-2 workspace state before test reset
    if include_turn2 and turn2_cmds:
        pts_list = _pro_rate_points(20, len(turn2_cmds))
        for idx, (cmd, pts) in enumerate(zip(turn2_cmds, pts_list), start=1):
            ok, err = _run_shell_check(cmd, grading_dir, grader_env, cmd_timeout_sec)
            record(f"turn2_oracle_{idx}", "turn2", pts, ok, err)

    # 2. Reset colliding test files to baseline_sha and inject held-out gold test patch
    patch_file = sandbox.extract_heldout_test_patch(task, cache_root)
    patch_error: str | None = None
    if patch_file and patch_file.is_file() and patch_file.stat().st_size > 0:
        patch_bytes = patch_file.read_bytes()
        touched = sorted(set(test_paths) | set(_patch_target_paths(patch_bytes)))
        _reset_test_paths_to_baseline(grading_dir, touched, baseline_sha)
        ap = subprocess.run(
            ["git", "apply", "--whitespace=nowarn", str(patch_file)],
            cwd=str(grading_dir),
            capture_output=True,
            text=True,
        )
        if ap.returncode != 0:
            patch_error = f"Failed to apply held-out test patch: {ap.stderr.strip()[:500]}"

    # 3. Held-out FAIL_TO_PASS checks (60 pts)
    f2p_budget = 60 if p2p_cmds else 85
    if f2p_cmds:
        pts_list = _pro_rate_points(f2p_budget, len(f2p_cmds))
        for idx, (cmd, pts) in enumerate(zip(f2p_cmds, pts_list), start=1):
            if patch_error:
                record(f"fail_to_pass_{idx}", "fail_to_pass", pts, False, patch_error)
            else:
                ok, err = _run_shell_check(cmd, grading_dir, grader_env, cmd_timeout_sec)
                record(f"fail_to_pass_{idx}", "fail_to_pass", pts, ok, err)

    # 4. Held-out PASS_TO_PASS regression checks (25 pts)
    if p2p_cmds:
        pts_list = _pro_rate_points(25, len(p2p_cmds))
        for idx, (cmd, pts) in enumerate(zip(p2p_cmds, pts_list), start=1):
            if patch_error:
                record(f"pass_to_pass_{idx}", "pass_to_pass", pts, False, patch_error)
            else:
                ok, err = _run_shell_check(cmd, grading_dir, grader_env, cmd_timeout_sec)
                record(f"pass_to_pass_{idx}", "pass_to_pass", pts, ok, err)

    earned = sum(r["earned"] for r in checks)
    max_pts = sum(r["max_points"] for r in checks)
    by_cat: dict[str, dict[str, int]] = {}
    for r in checks:
        c = by_cat.setdefault(r["category"], {"earned": 0, "max": 0})
        c["earned"] += r["earned"]
        c["max"] += r["max_points"]

    return {
        "repo": str(grading_dir),
        "task_id": task["id"],
        "score": earned,
        "max_score": max_pts,
        "pct": round((earned / max_pts * 100.0) if max_pts else 0.0, 2),
        "by_category": by_cat,
        "checks": checks,
        "isolated_subprocess": True,
        "heldout_patch_applied": bool(patch_file and not patch_error),
    }


def grade_trial(
    task: dict[str, Any],
    *,
    workspace_dir: Path,
    grading_dir: Path | None = None,
    cache_root: Path | None = None,
    include_turn2: bool = False,
    cmd_timeout_sec: int = 300,
) -> dict[str, Any]:
    """Grade `workspace_dir` inside a separate disposable `grading_dir` with API keys scrubbed."""
    resolved_cache = cache_root or sandbox.default_cache_root()
    own_temp: tempfile.TemporaryDirectory[str] | None = None
    if grading_dir is None:
        own_temp = tempfile.TemporaryDirectory(prefix=f"edk-grade-{task['id']}-")
        target_grading_dir = Path(own_temp.name) / "grading_workspace"
    else:
        target_grading_dir = grading_dir

    try:
        _clone_for_grading(workspace_dir.resolve(), target_grading_dir)
        # Preserve original workspace check on `scratch/` before grading temp dirs
        if (workspace_dir / "scratch").exists() and not (target_grading_dir / "scratch").exists():
            (target_grading_dir / "scratch").mkdir(exist_ok=True)

        with tempfile.TemporaryDirectory(prefix="edk-grader-home-") as gh:
            gh_path = Path(gh)
            grader_home = gh_path / "home"
            grader_tmp = gh_path / "tmp"
            grader_home.mkdir()
            grader_tmp.mkdir()
            grader_env = sandbox.build_isolated_subprocess_env(
                home_dir=grader_home,
                tmp_dir=grader_tmp,
                workspace_dir=target_grading_dir,
                for_agy=False,
            )

            gtype = (task.get("grading") or {}).get("type", "bundled_hidden_tests")
            if gtype == "bundled_hidden_tests":
                report = hidden_tests.run_checks_isolated(
                    target_grading_dir,
                    include_turn2=include_turn2,
                    env=grader_env,
                    timeout=cmd_timeout_sec,
                )
                report["repo"] = str(workspace_dir.resolve())
                report["task_id"] = task["id"]
                return report
            if gtype == "bundled_web_hidden_tests":
                report = hidden_web_tests.run_checks_isolated(
                    target_grading_dir,
                    include_turn2=include_turn2,
                    env=grader_env,
                    timeout=cmd_timeout_sec,
                )
                report["repo"] = str(workspace_dir.resolve())
                report["task_id"] = task["id"]
                return report
            if gtype == "test_oracle":
                report = grade_test_oracle_task(
                    task,
                    grading_dir=target_grading_dir,
                    cache_root=resolved_cache,
                    grader_env=grader_env,
                    include_turn2=include_turn2,
                    cmd_timeout_sec=cmd_timeout_sec,
                )
                report["repo"] = str(workspace_dir.resolve())
                return report
            raise ValueError(f"Unsupported grading type: {gtype!r}")
    finally:
        if own_temp is not None:
            own_temp.cleanup()
