#!/usr/bin/env python3
"""Import multi-file benchmark tasks from GitHub PRs or SWE-bench / FeatureBench JSONL into `eval/tasks.json`.

Examples:
  # Import a merged multi-file GitHub PR (enforcing >= 3 files and >= 120 changed lines)
  python3 eval/import_tasks.py github-pr --repo BerriAI/litellm --pr 60792 --tier tier2-prod-ai

  # Import filtered instances (>= 3 files, >= 120 patch lines) from a SWE-bench Pro / FeatureBench JSONL export
  python3 eval/import_tasks.py dataset-jsonl --input swebench_pro.jsonl --tier tier1-swebench-pro --limit 5
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any
import urllib.request

DEFAULT_TASKS_FILE = Path(__file__).resolve().parent / "tasks.json"
TEST_PATH_RE = re.compile(r"(^|/)(tests?|__tests__|specs?)/|(_test\.go$)|(\.(test|spec|clienttest|servertest)\.[jt]sx?$)|(^test_.*\.py$)")


def is_test_path(rel_path: str) -> bool:
    return bool(TEST_PATH_RE.search(rel_path))


def _load_manifest(tasks_file: Path) -> dict[str, Any]:
    return json.loads(tasks_file.read_text(encoding="utf-8"))


def _save_manifest(tasks_file: Path, data: dict[str, Any]) -> None:
    tasks_file.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _gh_json(args: list[str]) -> Any:
    gh_bin = shutil.which("gh")
    if gh_bin:
        p = subprocess.run([gh_bin, *args], capture_output=True, text=True, check=True)
        return json.loads(p.stdout)
    raise FileNotFoundError("`gh` CLI not found on PATH; install GitHub CLI or use `dataset-jsonl`.")


def _github_api_get(endpoint: str) -> Any:
    if shutil.which("gh"):
        return _gh_json(["api", endpoint])
    url = f"https://api.github.com/{endpoint.lstrip('/')}"
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "edk-eval"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def build_task_from_github_pr(
    repo: str,
    pr_number: int,
    *,
    task_id: str | None = None,
    tier: str = "tier2-prod-ai",
    setup_cmd: str | None = None,
    min_files: int = 3,
    min_lines: int = 120,
) -> dict[str, Any]:
    pr = _github_api_get(f"repos/{repo}/pulls/{pr_number}")
    merge_sha = pr.get("merge_commit_sha")
    if not pr.get("merged") or not merge_sha:
        raise ValueError(f"{repo}#{pr_number} is not merged or has no merge_commit_sha")

    commit = _github_api_get(f"repos/{repo}/commits/{merge_sha}")
    parents = [p["sha"] for p in (commit.get("parents") or [])]
    if not parents:
        raise ValueError(f"Commit {merge_sha} has no parent commit")
    base_commit = parents[0]

    files = commit.get("files") or []
    total_lines = sum(int(f.get("additions", 0)) + int(f.get("deletions", 0)) for f in files)
    test_files = [f["filename"] for f in files if is_test_path(f["filename"])]
    code_files = [f["filename"] for f in files if not is_test_path(f["filename"])]

    if len(files) < min_files or total_lines < min_lines:
        raise ValueError(
            f"{repo}#{pr_number} touches {len(files)} file(s) and {total_lines} line(s); "
            f"minimum required is {min_files} files and {min_lines} lines to avoid negative-ROI inline collapse."
        )
    if not test_files or not code_files:
        raise ValueError(f"{repo}#{pr_number} must modify both production files and unit test files.")

    owner_name = repo.split("/")[-1].lower()
    slug = task_id or f"{owner_name}-pr-{pr_number}"
    lang = "typescript" if any(f.endswith((".ts", ".tsx")) for f in code_files) else (
        "go" if any(f.endswith(".go") for f in code_files) else "python"
    )

    if lang == "python":
        default_test_cmd = "pytest -q " + " ".join(test_files)
    elif lang == "go":
        pkgs = sorted({"./" + str(Path(f).parent) + "/..." for f in test_files})
        default_test_cmd = "go test " + " ".join(pkgs)
    else:
        default_test_cmd = "pnpm test " + " ".join(test_files)

    title = pr.get("title") or f"{repo}#{pr_number}"
    body = (pr.get("body") or "").strip()
    prompt = (
        f"Implement the following multi-module change in `{repo}`:\n\n"
        f"### {title}\n\n{body[:3000]}\n\n"
        f"Ensure all affected modules and unit tests pass cleanly (`{default_test_cmd}`) with zero stray files."
    )

    return {
        "id": slug,
        "tier": tier,
        "title": f"{repo}: {title}",
        "language": lang,
        "source_benchmark": f"Curated Historical OSS PR ({repo}#{pr_number})",
        "source": {
            "type": "git",
            "repo_url": f"https://github.com/{repo}.git",
            "base_commit": base_commit,
            "gold_commit": merge_sha,
        },
        "setup_cmd": setup_cmd,
        "prompts": {"turn1": prompt, "turn2": None},
        "grading": {
            "type": "test_oracle",
            "test_paths": test_files,
            "agent_test_cmd": default_test_cmd,
            "fail_to_pass_cmds": [default_test_cmd],
            "pass_to_pass_cmds": [],
        },
    }


def import_from_dataset_jsonl(
    jsonl_path: Path,
    *,
    tier: str,
    min_files: int,
    min_lines: int,
    limit: int,
    patches_dir: Path,
) -> list[dict[str, Any]]:
    """Filter and convert SWE-bench / SWE-bench Pro / FeatureBench JSONL records."""
    imported: list[dict[str, Any]] = []
    patches_dir.mkdir(parents=True, exist_ok=True)

    for raw_line in jsonl_path.read_text(encoding="utf-8").splitlines():
        if not raw_line.strip():
            continue
        row = json.loads(raw_line)
        patch = row.get("patch") or ""
        test_patch = row.get("test_patch") or ""
        changed_files = re.findall(r"^\+\+\+ b/(.+)$", patch, flags=re.MULTILINE)
        changed_lines = sum(
            1
            for ln in patch.splitlines()
            if (ln.startswith("+") or ln.startswith("-")) and not ln.startswith(("+++", "---"))
        )
        if len(changed_files) < min_files or changed_lines < min_lines:
            continue

        inst_id = str(row["instance_id"])
        repo = str(row["repo"])
        base_commit = str(row["base_commit"])
        problem = str(row.get("problem_statement") or row.get("instruction") or "").strip()

        f2p_raw = row.get("FAIL_TO_PASS") or row.get("fail_to_pass") or []
        p2p_raw = row.get("PASS_TO_PASS") or row.get("pass_to_pass") or []
        f2p = json.loads(f2p_raw) if isinstance(f2p_raw, str) else list(f2p_raw)
        p2p = json.loads(p2p_raw) if isinstance(p2p_raw, str) else list(p2p_raw)

        slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", inst_id).strip("-").lower()[:64]
        patch_out = patches_dir / f"{slug}.test.patch"
        patch_out.write_text(test_patch, encoding="utf-8")
        test_paths = re.findall(r"^\+\+\+ b/(.+)$", test_patch, flags=re.MULTILINE)

        f2p_cmds = [f"pytest -q {t}" for t in f2p[:10]] if f2p else ["pytest -q " + " ".join(test_paths)]
        p2p_cmds = ["pytest -q " + " ".join(p2p[:15])] if p2p else []

        imported.append(
            {
                "id": slug,
                "tier": tier,
                "title": f"{repo}: {inst_id}",
                "language": "python",
                "source_benchmark": f"Dataset Import ({jsonl_path.name}: {inst_id})",
                "source": {
                    "type": "git",
                    "repo_url": f"https://github.com/{repo}.git",
                    "base_commit": base_commit,
                    "gold_commit": None,
                },
                "setup_cmd": None,
                "prompts": {
                    "turn1": f"{problem}\n\nAdd or update unit tests covering your changes and verify all affected tests pass.",
                    "turn2": None,
                },
                "grading": {
                    "type": "test_oracle",
                    "heldout_test_patch_file": str(patch_out),
                    "test_paths": test_paths,
                    "agent_test_cmd": None,
                    "fail_to_pass_cmds": f2p_cmds,
                    "pass_to_pass_cmds": p2p_cmds,
                },
            }
        )
        if len(imported) >= limit:
            break
    return imported


def main() -> int:
    parser = argparse.ArgumentParser(description="Import filtered multi-file tasks into eval/tasks.json")
    parser.add_argument("--tasks-file", default=str(DEFAULT_TASKS_FILE), help="Path to tasks.json manifest")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_pr = sub.add_parser("github-pr", help="Import a merged multi-file GitHub PR")
    p_pr.add_argument("--repo", required=True, help="owner/name (e.g. BerriAI/litellm)")
    p_pr.add_argument("--pr", type=int, required=True, help="Merged PR number")
    p_pr.add_argument("--id", default=None, help="Custom task slug")
    p_pr.add_argument("--tier", default="tier2-prod-ai", help="Tier label in tasks.json")
    p_pr.add_argument("--setup-cmd", default=None, help="Optional one-time dependency setup command")
    p_pr.add_argument("--min-files", type=int, default=3, help="Minimum changed files (default: 3)")
    p_pr.add_argument("--min-lines", type=int, default=120, help="Minimum changed lines (default: 120)")

    p_ds = sub.add_parser("dataset-jsonl", help="Import filtered tasks from SWE-bench Pro / FeatureBench JSONL")
    p_ds.add_argument("--input", required=True, help="Path to JSONL file")
    p_ds.add_argument("--tier", default="tier1-swebench-pro", help="Tier label")
    p_ds.add_argument("--min-files", type=int, default=3, help="Minimum code files in gold patch (default: 3)")
    p_ds.add_argument("--min-lines", type=int, default=120, help="Minimum changed lines in gold patch (default: 120)")
    p_ds.add_argument("--limit", type=int, default=5, help="Max tasks to import")

    args = parser.parse_args()
    tasks_file = Path(args.tasks_file).resolve()
    manifest = _load_manifest(tasks_file)
    existing_ids = {t["id"] for t in manifest.get("tasks", [])}

    if args.cmd == "github-pr":
        new_tasks = [
            build_task_from_github_pr(
                args.repo,
                args.pr,
                task_id=args.id,
                tier=args.tier,
                setup_cmd=args.setup_cmd,
                min_files=args.min_files,
                min_lines=args.min_lines,
            )
        ]
    else:
        patches_dir = tasks_file.parent / "heldout_patches"
        new_tasks = import_from_dataset_jsonl(
            Path(args.input).resolve(),
            tier=args.tier,
            min_files=args.min_files,
            min_lines=args.min_lines,
            limit=args.limit,
            patches_dir=patches_dir,
        )

    added = 0
    for t in new_tasks:
        if t["id"] in existing_ids:
            manifest["tasks"] = [ t if cur["id"] == t["id"] else cur for cur in manifest["tasks"] ]
        else:
            manifest["tasks"].append(t)
        added += 1
        print(f"[imported] {t['id']} ({t['tier']} — {t['title']})")

    _save_manifest(tasks_file, manifest)
    print(f"Updated {tasks_file} ({added} task(s) imported).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
