#!/usr/bin/env python3
"""Hermetic sandbox, isolated HOME, and clean git-baseline builder for 4-arm evaluations.

Eliminates five cross-run contamination vectors:
  1. In-repo `trials/<arm>` placement (where `..` exposes `eval/hidden_tests.py`,
     `results/`, and sibling arms) -> moves every trial outside the eval repo
     and outside `/tmp` (which Linux sandboxes mount read-write) into `0700`
     per-trial directories under `~/.cache/edk-eval/runs/<run_id>/`.
  2. Global `~/.gemini` plugin toggling & shared `agy server` state -> creates a
     private `HOME` per `(task, arm)` trial seeded ONLY with OAuth credentials,
     installing `efficient-delegation-kit` exclusively inside the
     `delegation-kit` arm's `HOME` and running `agy --no-server --sandbox`.
  3. Git commit-history oracle leakage on historical OSS PRs -> materializes
     trial workspaces via `git archive <base_commit>` into a fresh single-commit
     git repository with zero remotes and zero future git objects.
  4. Held-out test-patch leakage -> stores gold test diffs exclusively in the
     off-sandbox cache and applies them only to a separate post-run
     `grading_workspace/` copy after `agy` exits.
  5. Redundant dependency installs across parallel arms -> prepares and caches
     `<task_id>@<base_commit>` once (including offline `.venv`/`node_modules`
     excluded via `.git/info/exclude`), then clones independent sandboxes for
     each parallel arm.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
from typing import Any

import generate_logs
import generate_web_logs

EVAL_DIR = Path(__file__).resolve().parent
EVAL_REPO_ROOT = EVAL_DIR.parent

# Minimal auth-only files copied from the host ~/.gemini into each trial's isolated HOME.
# Excludes config/plugins, config.json, edk-models.json, brain/, conversations/,
# conversation_summaries.db, history.jsonl, and settings.json.
HOST_AUTH_REL_PATHS: tuple[str, ...] = (
    "oauth_creds.json",
    "google_accounts.json",
    "installation_id",
    "antigravity-cli/antigravity-oauth-token-unified",
    "antigravity-cli/antigravity-oauth-token-unified-session",
    "antigravity-cli/installation_id",
    "antigravity-cli/jetski_state.pbtxt",
    "antigravity/antigravity-oauth-token-unified",
    "antigravity/antigravity-oauth-token-unified-session",
    "antigravity/installation_id",
    "antigravity/jetski_state.pbtxt",
)

GIT_IGNORE_EXCLUDES: tuple[str, ...] = (
    ".venv/",
    ".venv",
    "node_modules/",
    "node_modules",
    ".pytest_cache/",
    "__pycache__/",
    "*.pyc",
)

SECRET_ENV_VARS: tuple[str, ...] = (
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GH_TOKEN",
    "GITHUB_TOKEN",
    "FIREBASE_TOKEN",
)


def _is_secret_env_var(name: str) -> bool:
    upper = name.upper()
    return name in SECRET_ENV_VARS or upper.endswith(("_API_KEY", "_TOKEN", "_SECRET"))


def resolve_cli_api_key(api_key_env: str = "GEMINI_API_KEY", environ: dict[str, str] | None = None) -> str | None:
    """Resolve `GEMINI_API_KEY` (or custom `--api-key-env`) without logging it."""
    src = environ if environ is not None else os.environ
    for key in (api_key_env, "GEMINI_API_KEY"):
        if key and src.get(key, "").strip():
            return src[key].strip()
    return None


@dataclass(frozen=True)
class TrialSandbox:
    run_id: str
    task_id: str
    arm: str
    root_dir: Path
    workspace_dir: Path
    home_dir: Path
    tmp_dir: Path
    grading_dir: Path
    plugin_audit: list[dict[str, Any]]

    @property
    def cli_brain_dir(self) -> Path:
        return self.home_dir / ".gemini" / "antigravity-cli" / "brain"

    @property
    def app_brain_dir(self) -> Path:
        return self.home_dir / ".gemini" / "antigravity" / "brain"

    def active_brain_dirs(self) -> list[Path]:
        return [d for d in (self.cli_brain_dir, self.app_brain_dir) if d.exists()]


def default_cache_root() -> Path:
    override = os.environ.get("EDK_EVAL_CACHE_DIR")
    if override:
        return Path(override).expanduser().resolve()
    xdg = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg).expanduser() if xdg else (Path.home() / ".cache")
    return (base / "edk-eval").resolve()


def validate_sandbox_root(
    sandbox_root: Path,
    *,
    eval_repo_root: Path = EVAL_REPO_ROOT,
    allow_unsafe_root: bool = False,
) -> Path:
    resolved = sandbox_root.expanduser().resolve()
    repo_resolved = eval_repo_root.resolve()

    if not allow_unsafe_root:
        if resolved == repo_resolved or repo_resolved in resolved.parents:
            raise ValueError(
                f"Refusing to place sandboxes inside the eval repository ({resolved}); "
                "parent-directory traversal could expose eval/hidden_tests.py or results/."
            )
        tmp_root = Path(tempfile.gettempdir()).resolve()
        if resolved == tmp_root or tmp_root in resolved.parents:
            raise ValueError(
                f"Refusing to place sandboxes under {tmp_root} ({resolved}); "
                "standard Linux sandboxes mount /tmp read-write across processes. "
                "Use ~/.cache/edk-eval (default) or pass --allow-tmp-sandbox if intentional."
            )
    return resolved


def _chmod_private(path: Path) -> None:
    try:
        path.chmod(stat.S_IRWXU)
    except OSError:
        pass


def _repo_slug(repo_url: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "_", repo_url.rstrip("/").removesuffix(".git"))
    digest = hashlib.sha256(repo_url.encode("utf-8")).hexdigest()[:10]
    return f"{cleaned[-48:]}_{digest}"


def ensure_git_commits_cached(
    repo_url: str,
    commits: list[str],
    cache_root: Path,
) -> Path:
    """Fetch exact commit SHAs into an off-sandbox bare git repository."""
    repos_dir = cache_root / "repos"
    repos_dir.mkdir(parents=True, exist_ok=True)
    _chmod_private(repos_dir)
    bare_dir = repos_dir / f"{_repo_slug(repo_url)}.git"

    if not (bare_dir / "HEAD").exists():
        bare_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "--bare"], cwd=str(bare_dir), check=True, capture_output=True)
        subprocess.run(
            ["git", "remote", "add", "origin", repo_url],
            cwd=str(bare_dir),
            check=True,
            capture_output=True,
        )

    missing: list[str] = []
    for sha in commits:
        if not sha:
            continue
        chk = subprocess.run(
            ["git", "cat-file", "-e", f"{sha}^{{commit}}"],
            cwd=str(bare_dir),
            capture_output=True,
            text=True,
        )
        if chk.returncode != 0:
            missing.append(sha)

    if missing:
        cmd = ["git", "fetch", "--depth=1", "--no-tags", "origin", *missing]
        p = subprocess.run(cmd, cwd=str(bare_dir), capture_output=True, text=True)
        if p.returncode != 0:
            # Fallback unshallow fetch for servers disallowing exact-SHA shallow fetch
            p2 = subprocess.run(["git", "fetch", "--no-tags", "origin"], cwd=str(bare_dir), capture_output=True, text=True)
            if p2.returncode != 0:
                raise RuntimeError(
                    f"Failed to fetch {missing} from {repo_url}:\n{p.stderr}\n{p2.stderr}"
                )
    return bare_dir


def extract_git_tree_without_history(bare_or_source_repo: Path, commit_sha: str, dest_dir: Path) -> None:
    """Materialize ONLY the working tree of `commit_sha` via `git archive` (zero `.git` history)."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    archive_path = dest_dir.parent / f".archive_{commit_sha[:12]}_{os.getpid()}.tar"
    try:
        subprocess.run(
            ["git", "archive", "--format=tar", "-o", str(archive_path), commit_sha],
            cwd=str(bare_or_source_repo),
            check=True,
            capture_output=True,
        )
        with tarfile.open(archive_path, "r") as tf:
            try:
                tf.extractall(path=dest_dir, filter="data")
            except TypeError:
                # Python < 3.12 fallback
                tf.extractall(path=dest_dir)
    finally:
        archive_path.unlink(missing_ok=True)


SAFE_TEST_OR_FIXTURE_PATH_RE = re.compile(
    r"(^|/)(tests?|__tests__|specs?|testdata|test_data|fixtures?|mocks?|__snapshots__)/"
    r"|(_test\.go$)"
    r"|(\.(test|spec|clienttest|servertest)\.[jt]sx?$)"
    r"|((^|/)test_[^/]+\.py$)"
    r"|((^|/)[^/]+_test\.py$)"
    r"|((^|/)conftest\.py$)"
)


def is_safe_test_or_fixture_path(rel_path: str) -> bool:
    return bool(SAFE_TEST_OR_FIXTURE_PATH_RE.search(rel_path.replace("\\", "/")))


def extract_heldout_test_patch(
    task: dict[str, Any],
    cache_root: Path,
) -> Path | None:
    """Compute and store the held-out gold test diff outside all trial sandboxes."""
    grading = task.get("grading") or {}
    explicit_patch = grading.get("heldout_test_patch_file")
    if explicit_patch:
        p = Path(explicit_patch)
        if not p.is_absolute():
            p = (EVAL_REPO_ROOT / p).resolve()
        return p

    src = task.get("source") or {}
    if src.get("type") != "git":
        return None
    base_commit = src.get("base_commit")
    gold_commit = src.get("gold_commit")
    test_paths = list(grading.get("test_paths") or [])
    if not (base_commit and gold_commit and test_paths):
        return None

    unsafe_inputs = [tp for tp in test_paths if not is_safe_test_or_fixture_path(tp)]
    if unsafe_inputs:
        raise ValueError(
            f"Task `{task['id']}` grading.test_paths contains non-test path(s) {unsafe_inputs}; "
            "specify concrete test/testdata files so held-out patches never overwrite production code."
        )

    paths_digest = hashlib.sha256("\n".join(sorted(test_paths)).encode("utf-8")).hexdigest()[:10]
    patches_dir = cache_root / "patches"
    patches_dir.mkdir(parents=True, exist_ok=True)
    _chmod_private(patches_dir)
    patch_file = patches_dir / f"{task['id']}_{base_commit[:10]}_{gold_commit[:10]}_{paths_digest}.test.patch"
    if patch_file.exists():
        return patch_file

    bare_dir = ensure_git_commits_cached(src["repo_url"], [base_commit, gold_commit], cache_root)
    p = subprocess.run(
        ["git", "diff", "--binary", base_commit, gold_commit, "--", *test_paths],
        cwd=str(bare_dir),
        check=True,
        capture_output=True,
    )
    diff_text = p.stdout.decode("utf-8", errors="replace")
    diff_targets = [
        m.strip()
        for m in re.findall(r"^\+\+\+ b/(.+)$", diff_text, flags=re.MULTILINE)
        if m.strip() != "/dev/null"
    ]
    leaked_prod = [t for t in diff_targets if not is_safe_test_or_fixture_path(t)]
    if leaked_prod:
        raise ValueError(
            f"Held-out test patch for `{task['id']}` touched non-test production file(s): {leaked_prod}"
        )

    patch_file.write_bytes(p.stdout)
    return patch_file


def _init_clean_baseline_git(workspace_dir: Path, label: str) -> None:
    """Initialize a fresh 1-commit git repo with zero remotes and clean excludes."""
    git_dir = workspace_dir / ".git"
    if git_dir.exists():
        shutil.rmtree(git_dir)

    # Remove any workspace-level `.agents/delegation-models.json` or `.agents/plugins`
    # from upstream repos so all 4 arms see identical customization baselines.
    for dot in (".agents", ".agent", "_agents", "_agent"):
        for sub in ("delegation-models.json", "config/delegation-models.json", "plugins", "plugins.json"):
            cand = workspace_dir / dot / sub
            if cand.is_dir():
                shutil.rmtree(cand)
            elif cand.exists():
                cand.unlink()

    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_AUTHOR_NAME": "edk-eval",
        "GIT_AUTHOR_EMAIL": "edk-eval@localhost",
        "GIT_COMMITTER_NAME": "edk-eval",
        "GIT_COMMITTER_EMAIL": "edk-eval@localhost",
    }
    subprocess.run(["git", "init", "-b", "main"], cwd=str(workspace_dir), env=env, check=True, capture_output=True)
    exclude_file = workspace_dir / ".git" / "info" / "exclude"
    exclude_file.parent.mkdir(parents=True, exist_ok=True)
    existing = exclude_file.read_text(encoding="utf-8") if exclude_file.exists() else ""
    exclude_file.write_text(existing.rstrip() + "\n" + "\n".join(GIT_IGNORE_EXCLUDES) + "\n", encoding="utf-8")

    subprocess.run(["git", "add", "-A"], cwd=str(workspace_dir), env=env, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "--allow-empty", "-m", f"Baseline snapshot ({label})"],
        cwd=str(workspace_dir),
        env=env,
        check=True,
        capture_output=True,
    )
    root_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=str(workspace_dir),
        env=env,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    (workspace_dir / ".git" / "edk_baseline_sha").write_text(f"{root_sha}\n", encoding="utf-8")


def prepare_task_baseline_template(
    task: dict[str, Any],
    cache_root: Path,
    *,
    benchmark_repo_override: Path | None = None,
    skip_setup: bool = False,
    force_rebuild: bool = False,
) -> Path:
    """Build (or reuse) a clean, pre-configured baseline template for `task` once before fanning out arms."""
    baselines_dir = cache_root / "baselines"
    baselines_dir.mkdir(parents=True, exist_ok=True)
    _chmod_private(baselines_dir)

    src = task.get("source") or {}
    src_type = src.get("type", "local")
    task_id = task["id"]

    if src_type == "local":
        local_src = (
            benchmark_repo_override.resolve()
            if benchmark_repo_override
            else (EVAL_REPO_ROOT / src.get("path", "benchmark_repo")).resolve()
        )
        template_dir = baselines_dir / f"{task_id}__local"
        if template_dir.exists():
            shutil.rmtree(template_dir)
        shutil.copytree(
            local_src,
            template_dir,
            ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc", "scratch"),
        )
        if src.get("generate_incident_log"):
            log_file = template_dir / "logs" / "prod_incidents.jsonl"
            if not log_file.exists():
                generate_logs.generate_incident_log(log_file)
        if src.get("generate_web_incident_log"):
            web_log = template_dir / "logs" / "ui_audit_incidents.jsonl"
            if not web_log.exists():
                generate_web_logs.generate_web_incident_log(web_log)
        _init_clean_baseline_git(template_dir, task_id)
        return template_dir

    if src_type != "git":
        raise ValueError(f"Unsupported task source type: {src_type!r}")

    repo_url = src["repo_url"]
    base_commit = src["base_commit"]
    gold_commit = src.get("gold_commit")
    commits = [base_commit] + ([gold_commit] if gold_commit else [])

    template_dir = baselines_dir / f"{task_id}__{base_commit[:12]}"
    ready_marker = template_dir / ".git" / "edk_baseline_ready"
    if template_dir.exists() and ready_marker.exists() and not force_rebuild:
        extract_heldout_test_patch(task, cache_root)
        return template_dir

    if template_dir.exists():
        shutil.rmtree(template_dir)

    bare_dir = ensure_git_commits_cached(repo_url, commits, cache_root)
    extract_heldout_test_patch(task, cache_root)
    extract_git_tree_without_history(bare_dir, base_commit, template_dir)
    _init_clean_baseline_git(template_dir, f"{task_id}@{base_commit[:12]}")

    setup_cmd = task.get("setup_cmd")
    if setup_cmd and not skip_setup:
        p = subprocess.run(
            setup_cmd,
            shell=True,
            cwd=str(template_dir),
            capture_output=True,
            text=True,
        )
        if p.returncode != 0:
            raise RuntimeError(
                f"Baseline setup_cmd failed for task `{task_id}`:\n"
                f"Command: {setup_cmd}\nStdout:\n{p.stdout[-1500:]}\nStderr:\n{p.stderr[-1500:]}"
            )
        # Re-verify git working tree is clean after setup_cmd (ignoring .venv/node_modules)
        status = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(template_dir),
            capture_output=True,
            text=True,
            check=True,
        )
        if status.stdout.strip():
            # Reset any lockfile timestamp drift touched by package managers
            subprocess.run(["git", "checkout", "--", "."], cwd=str(template_dir), check=True, capture_output=True)

    ready_marker.write_text("ok\n", encoding="utf-8")
    return template_dir


def resolve_plugin_bundle(
    cache_root: Path,
    *,
    plugin_dir: Path | None = None,
    plugin_source: str | None = None,
    plugin_name: str = "efficient-delegation-kit",
    host_home: Path | None = None,
) -> Path:
    """Resolve a clean filesystem directory for `efficient-delegation-kit` without mutating host `~/.gemini`."""
    if plugin_dir is not None:
        resolved = plugin_dir.expanduser().resolve()
        if not (resolved / "plugin.json").is_file():
            raise FileNotFoundError(f"No plugin.json found in --plugin-dir {resolved}")
        return resolved

    # 1. Sibling local checkout (common during active plugin + eval development)
    sibling = (EVAL_REPO_ROOT.parent / plugin_name).resolve()
    if (sibling / "plugin.json").is_file():
        return sibling

    # 2. Installed plugin in host ~/.gemini/config/plugins/<plugin_name>
    real_home = (host_home or Path.home()).resolve()
    installed = real_home / ".gemini" / "config" / "plugins" / plugin_name
    if (installed / "plugin.json").is_file():
        return installed

    # 3. Clone from git URL into off-sandbox cache (zero mutation of host ~/.gemini)
    if plugin_source and (plugin_source.startswith("https://") or plugin_source.startswith("git@") or Path(plugin_source).exists()):
        src_path = Path(plugin_source).expanduser()
        if src_path.exists() and (src_path / "plugin.json").is_file():
            return src_path.resolve()
        cached_plugin = cache_root / "plugin_cache" / plugin_name
        if not (cached_plugin / "plugin.json").is_file():
            if cached_plugin.exists():
                shutil.rmtree(cached_plugin)
            cached_plugin.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                ["git", "clone", "--depth=1", plugin_source, str(cached_plugin)],
                check=True,
                capture_output=True,
                text=True,
            )
        return cached_plugin

    raise FileNotFoundError(
        f"Could not locate `{plugin_name}` locally or via --plugin-source. "
        "Pass --plugin-dir /path/to/efficient-delegation-kit or --plugin-source <git_url>."
    )


def seed_isolated_home(
    trial_home: Path,
    *,
    arm: str,
    plugin_bundle_dir: Path | None,
    plugin_name: str = "efficient-delegation-kit",
    edk_preset: str | None = None,
    available_models: set[str] | None = None,
    inherit_settings: bool = False,
    use_api_key_provider: bool | None = None,
    api_key_env: str = "GEMINI_API_KEY",
    host_home: Path | None = None,
) -> None:
    """Create a hermetic `$HOME` containing only auth tokens (or Gemini API-key provider config) and arm-scoped plugin config."""
    if trial_home.exists():
        shutil.rmtree(trial_home)
    trial_home.mkdir(parents=True, exist_ok=True)
    _chmod_private(trial_home)

    real_home = (host_home or Path.home()).resolve()
    host_gemini = real_home / ".gemini"
    dest_gemini = trial_home / ".gemini"
    (dest_gemini / "config" / "plugins").mkdir(parents=True, exist_ok=True)
    (dest_gemini / "antigravity-cli" / "brain").mkdir(parents=True, exist_ok=True)
    _chmod_private(dest_gemini)

    has_api_key = (
        use_api_key_provider
        if use_api_key_provider is not None
        else (resolve_cli_api_key(api_key_env=api_key_env) is not None)
    )

    if host_gemini.is_dir():
        for rel in HOST_AUTH_REL_PATHS:
            src_file = host_gemini / rel
            try:
                if not src_file.is_file():
                    continue
                data = src_file.read_bytes()
            except OSError:
                continue
            dst_file = dest_gemini / rel
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            dst_file.write_bytes(data)
            try:
                dst_file.chmod(stat.S_IRUSR | stat.S_IWUSR)
            except OSError:
                pass

    settings_payload: dict[str, Any] = {}
    if inherit_settings and host_gemini.is_dir():
        settings_src = host_gemini / "antigravity-cli" / "settings.json"
        try:
            if settings_src.is_file():
                loaded = json.loads(settings_src.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    settings_payload.update(loaded)
        except (OSError, json.JSONDecodeError):
            pass

    if has_api_key:
        settings_payload["modelProvider"] = "gemini"
    elif settings_payload.get("modelProvider") == "gemini":
        # Avoid failing with "GEMINI_API_KEY is not set" when no API key is present
        settings_payload.pop("modelProvider", None)

    if settings_payload:
        settings_dst = dest_gemini / "antigravity-cli" / "settings.json"
        settings_dst.parent.mkdir(parents=True, exist_ok=True)
        settings_dst.write_text(json.dumps(settings_payload, indent=2) + "\n", encoding="utf-8")
        try:
            settings_dst.chmod(stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass

    # Install `efficient-delegation-kit` ONLY inside the `delegation-kit` arm's isolated HOME.
    if arm == "delegation-kit":
        if plugin_bundle_dir is None:
            raise ValueError("plugin_bundle_dir is required when provisioning arm='delegation-kit'")
        dest_plugin = dest_gemini / "config" / "plugins" / plugin_name
        shutil.copytree(
            plugin_bundle_dir,
            dest_plugin,
            ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc", ".pytest_cache"),
        )
        overlay: dict[str, Any] = {}
        if edk_preset:
            overlay["activePreset"] = edk_preset
        if available_models:
            lowered = " ".join(m.lower() for m in available_models)
            if "hydrogen" in lowered and "helium" not in lowered:
                # Direct Gemini API key mode (`GEMINI_API_KEY`) serves Hydrogen/Neon/Carbon
                # but not Helium; remap Helium pool slots to Hydrogen so subagents never 404.
                overlay["presets"] = {
                    "balanced": {
                        "fast": "Gemini Hydrogen (Medium)",
                        "ui": "Gemini Hydrogen (Medium)",
                    },
                    "saver": {
                        "fast": "Gemini Hydrogen (Medium)",
                        "ui": "Gemini Hydrogen (Medium)",
                        "pro": "Gemini Hydrogen (High)",
                        "max": "Gemini Hydrogen (XHigh)",
                    },
                    "frontier": {
                        "fast": "Gemini Hydrogen (High)",
                        "ui": "Gemini Hydrogen (Medium)",
                    },
                }
        if overlay:
            (dest_gemini / "edk-models.json").write_text(
                json.dumps(overlay, indent=2) + "\n",
                encoding="utf-8",
            )


def verify_isolated_plugins(
    agy_bin: str | None,
    trial_home: Path,
    arm: str,
    plugin_name: str = "efficient-delegation-kit",
) -> list[dict[str, Any]]:
    """Verify via `agy --no-server plugin list --json` that no unintended plugins leaked into `trial_home`."""
    if not agy_bin:
        plugins_dir = trial_home / ".gemini" / "config" / "plugins"
        names = sorted(p.name for p in plugins_dir.iterdir() if p.is_dir()) if plugins_dir.exists() else []
        items = [{"name": n, "enabled": True} for n in names]
    else:
        env = {**os.environ, "HOME": str(trial_home)}
        p = subprocess.run(
            [agy_bin, "--no-server", "plugin", "list", "--json"],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        items = json.loads(p.stdout or "[]")

    enabled_names = {item["name"] for item in items if isinstance(item, dict) and item.get("enabled")}
    if arm == "delegation-kit":
        if plugin_name not in enabled_names:
            raise RuntimeError(f"Isolation audit failed: `{plugin_name}` not enabled in delegation-kit HOME ({items})")
    else:
        if plugin_name in enabled_names:
            raise RuntimeError(f"Isolation audit failed: `{plugin_name}` leaked into `{arm}` HOME ({items})")
    return items


def _relocate_venv(venv_dir: Path, old_root: Path, new_root: Path) -> None:
    """Rewrite editable `.pth`/finder files and `.venv/bin` shebangs from `old_root` to `new_root`."""
    if not venv_dir.is_dir():
        return
    old_str = str(old_root.resolve())
    new_str = str(new_root.resolve())
    if old_str == new_str:
        return
    old_bytes = old_str.encode("utf-8")
    new_bytes = new_str.encode("utf-8")

    candidates: list[Path] = []
    bin_dir = venv_dir / "bin"
    if bin_dir.is_dir():
        candidates.extend(p for p in bin_dir.iterdir() if p.is_file() and not p.is_symlink())
    for sp in venv_dir.glob("lib/python*/site-packages"):
        if not sp.is_dir():
            continue
        for pattern in ("*.pth", "__editable__*.py", "*.egg-link", "*.dist-info/direct_url.json"):
            candidates.extend(p for p in sp.glob(pattern) if p.is_file() and not p.is_symlink())

    for file_path in candidates:
        try:
            raw = file_path.read_bytes()
        except OSError:
            continue
        # Skip compiled ELF binaries (e.g. copied python binary)
        if raw.startswith(b"\x7fELF") or b"\x00" in raw[:512]:
            continue
        if old_bytes in raw:
            file_path.write_bytes(raw.replace(old_bytes, new_bytes))


def _clone_baseline_to_workspace(baseline_dir: Path, workspace_dir: Path) -> None:
    """Clone `baseline_dir` into `workspace_dir` with independent inodes (CoW reflink when supported) and relocated `.venv`."""
    if workspace_dir.exists():
        shutil.rmtree(workspace_dir)
    workspace_dir.parent.mkdir(parents=True, exist_ok=True)

    cp_bin = shutil.which("cp")
    copied = False
    if cp_bin:
        p = subprocess.run(
            [cp_bin, "-a", "--reflink=auto", str(baseline_dir), str(workspace_dir)],
            capture_output=True,
            text=True,
        )
        copied = (p.returncode == 0 and workspace_dir.is_dir())
    if not copied:
        if workspace_dir.exists():
            shutil.rmtree(workspace_dir)
        shutil.copytree(baseline_dir, workspace_dir, symlinks=True)

    _relocate_venv(workspace_dir / ".venv", old_root=baseline_dir, new_root=workspace_dir)


def prepare_trial_sandbox(
    *,
    run_root: Path,
    run_id: str,
    task: dict[str, Any],
    arm: str,
    baseline_dir: Path,
    plugin_bundle_dir: Path | None,
    agy_bin: str | None = None,
    plugin_name: str = "efficient-delegation-kit",
    edk_preset: str | None = None,
    available_models: set[str] | None = None,
    inherit_settings: bool = False,
    api_key_env: str = "GEMINI_API_KEY",
    host_home: Path | None = None,
    force: bool = True,
) -> TrialSandbox:
    """Materialize a completely isolated trial sandbox (`workspace/`, `home/`, `tmp/`) for `(task, arm)`."""
    trial_root = run_root / f"{task['id']}__{arm}"
    if trial_root.exists():
        if not force:
            raise FileExistsError(f"Trial sandbox already exists: {trial_root} (pass --force to recreate)")
        shutil.rmtree(trial_root)

    trial_root.mkdir(parents=True, exist_ok=True)
    _chmod_private(trial_root)

    workspace_dir = trial_root / "workspace"
    home_dir = trial_root / "home"
    tmp_dir = trial_root / "tmp"
    grading_dir = trial_root / "grading_workspace"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    _chmod_private(tmp_dir)

    _clone_baseline_to_workspace(baseline_dir, workspace_dir)
    seed_isolated_home(
        home_dir,
        arm=arm,
        plugin_bundle_dir=plugin_bundle_dir,
        plugin_name=plugin_name,
        edk_preset=edk_preset,
        available_models=available_models,
        inherit_settings=inherit_settings,
        api_key_env=api_key_env,
        host_home=host_home,
    )
    audit = verify_isolated_plugins(agy_bin, home_dir, arm=arm, plugin_name=plugin_name)

    return TrialSandbox(
        run_id=run_id,
        task_id=task["id"],
        arm=arm,
        root_dir=trial_root,
        workspace_dir=workspace_dir,
        home_dir=home_dir,
        tmp_dir=tmp_dir,
        grading_dir=grading_dir,
        plugin_audit=audit,
    )


def build_isolated_subprocess_env(
    *,
    home_dir: Path,
    tmp_dir: Path,
    workspace_dir: Path,
    host_home: Path | None = None,
    edk_preset: str | None = None,
    for_agy: bool = True,
    api_key_env: str = "GEMINI_API_KEY",
    source_environ: dict[str, str] | None = None,
) -> dict[str, str]:
    """Construct a clean subprocess environment pinned to `home_dir` and `tmp_dir` without host EDK leaks.

    When `for_agy=True`, forwards `GEMINI_API_KEY` so `agy --no-server` authenticates inside the isolated `HOME`.
    When `for_agy=False` (post-run test grading subprocesses), scrubs all API keys and tokens.
    """
    real_home = (host_home or Path.home()).resolve()
    raw_env = source_environ if source_environ is not None else dict(os.environ)
    env = {
        k: v
        for k, v in raw_env.items()
        if not k.startswith("EDK_")
        and k not in {"PYTHONPATH", "PYTHONSTARTUP", "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"}
        and not _is_secret_env_var(k)
    }

    if for_agy:
        cli_key = resolve_cli_api_key(api_key_env=api_key_env, environ=raw_env)
        if cli_key:
            env["GEMINI_API_KEY"] = cli_key

    path_parts: list[str] = []
    if (workspace_dir / ".venv" / "bin").is_dir():
        path_parts.append(str(workspace_dir / ".venv" / "bin"))
        env["VIRTUAL_ENV"] = str(workspace_dir / ".venv")
        env["UV_NO_SYNC"] = "1"
    if (workspace_dir / "node_modules" / ".bin").is_dir():
        path_parts.append(str(workspace_dir / "node_modules" / ".bin"))
    if env.get("PATH"):
        path_parts.append(env["PATH"])

    env.update(
        {
            "HOME": str(home_dir),
            "TMPDIR": str(tmp_dir),
            "TMP": str(tmp_dir),
            "TEMP": str(tmp_dir),
            "XDG_CONFIG_HOME": str(home_dir / ".config"),
            "XDG_STATE_HOME": str(home_dir / ".local" / "state"),
            "PATH": os.pathsep.join(path_parts),
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_TERMINAL_PROMPT": "0",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )

    # Preserve read/build toolchain caches from host so Go/Rust/uv/pnpm binaries still locate toolchains
    toolchain_defaults = {
        "UV_CACHE_DIR": real_home / ".cache" / "uv",
        "PIP_CACHE_DIR": real_home / ".cache" / "pip",
        "GOMODCACHE": real_home / "go" / "pkg" / "mod",
        "GOCACHE": real_home / ".cache" / "go-build",
        "CARGO_HOME": real_home / ".cargo",
        "RUSTUP_HOME": real_home / ".rustup",
        "PNPM_STORE_DIR": real_home / ".local" / "share" / "pnpm" / "store",
        "npm_config_cache": real_home / ".npm",
    }
    for key, candidate in toolchain_defaults.items():
        if key not in env and candidate.exists():
            env[key] = str(candidate)

    if edk_preset:
        env["EDK_PRESET"] = edk_preset

    return env
