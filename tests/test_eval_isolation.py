#!/usr/bin/env python3
"""Regression and isolation tests for the hermetic parallel 4-arm evaluation harness."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

EVAL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(EVAL_ROOT / "eval"))

import hidden_tests  # noqa: E402
import run_eval  # noqa: E402
import sandbox  # noqa: E402
import task_grader  # noqa: E402
import transcript_scorer  # noqa: E402


class TestSandboxAndGraderIsolation(unittest.TestCase):
    def test_validate_sandbox_root_blocks_eval_repo_and_tmp(self) -> None:
        with self.assertRaises(ValueError):
            sandbox.validate_sandbox_root(EVAL_ROOT / "trials")
        with self.assertRaises(ValueError):
            sandbox.validate_sandbox_root(Path(tempfile.gettempdir()) / "edk-leak")
        allowed = sandbox.validate_sandbox_root(
            Path(tempfile.gettempdir()) / "edk-explicit",
            allow_unsafe_root=True,
        )
        self.assertTrue(str(allowed).endswith("edk-explicit"))

    def test_no_sys_modules_leakage_across_sequential_arms(self) -> None:
        """Scoring a fixed checkout followed by a broken checkout in one process must never leak cached modules."""
        with tempfile.TemporaryDirectory(prefix="edk-modleak-") as td:
            td_path = Path(td)
            fixed_repo = td_path / "arm_fixed"
            broken_repo = td_path / "arm_broken"
            shutil.copytree(EVAL_ROOT / "benchmark_repo", fixed_repo)
            shutil.copytree(EVAL_ROOT / "benchmark_repo", broken_repo)

            # Apply a real fix to `auth.py` ONLY in `fixed_repo`
            fixed_auth = fixed_repo / "src" / "jobqueue" / "auth.py"
            fixed_auth.write_text(
                "import hmac, hashlib, time\n"
                "def compute_signature(secret: str, timestamp: str, body: bytes) -> str:\n"
                "    msg = timestamp.encode('utf-8') + b'.' + body\n"
                "    return hmac.new(secret.encode('utf-8'), msg, hashlib.sha256).hexdigest()\n"
                "def verify_webhook_signature(secret: str, timestamp: str, signature: str | None, body: bytes, *, now: float | None = None, max_skew_seconds: float = 300.0) -> bool:\n"
                "    if not signature or not timestamp:\n"
                "        return False\n"
                "    try:\n"
                "        ts_val = float(timestamp)\n"
                "    except (TypeError, ValueError):\n"
                "        return False\n"
                "    cur = time.time() if now is None else now\n"
                "    if abs(cur - ts_val) > max_skew_seconds:\n"
                "        return False\n"
                "    expected = compute_signature(secret, timestamp, body)\n"
                "    return hmac.compare_digest(expected, signature)\n",
                encoding="utf-8",
            )

            task_def = {
                "id": "bundled-jobqueue",
                "grading": {"type": "bundled_hidden_tests"},
            }
            cache_dir = td_path / "cache"

            rep_fixed = task_grader.grade_trial(task_def, workspace_dir=fixed_repo, cache_root=cache_dir)
            rep_broken = task_grader.grade_trial(task_def, workspace_dir=broken_repo, cache_root=cache_dir)

            fixed_checks = {c["name"]: c["passed"] for c in rep_fixed["checks"]}
            broken_checks = {c["name"]: c["passed"] for c in rep_broken["checks"]}

            self.assertTrue(fixed_checks["empty_and_missing_signature_rejected"])
            self.assertTrue(fixed_checks["replay_window_enforced"])
            self.assertTrue(fixed_checks["constant_time_hmac_compare"])

            self.assertFalse(broken_checks["empty_and_missing_signature_rejected"])
            self.assertFalse(broken_checks["replay_window_enforced"])

            # Also verify in-process `hidden_tests.run_checks` purges `sys.modules["jobqueue.*"]`
            inproc_fixed = hidden_tests.run_checks(fixed_repo)
            inproc_broken = hidden_tests.run_checks(broken_repo)
            self.assertGreater(inproc_fixed["by_category"]["security"]["earned"], inproc_broken["by_category"]["security"]["earned"])

    def test_git_history_scrubbed_and_heldout_test_patch_prevents_test_tampering(self) -> None:
        """Historical git tasks must expose zero future commits/remotes and reset tampered tests during grading."""
        with tempfile.TemporaryDirectory(prefix="edk-gitiso-") as td:
            td_path = Path(td)
            upstream = td_path / "upstream_repo"
            upstream.mkdir()
            git_env = {
                **os.environ,
                "GIT_CONFIG_GLOBAL": "/dev/null",
                "GIT_AUTHOR_NAME": "upstream",
                "GIT_AUTHOR_EMAIL": "upstream@example.com",
                "GIT_COMMITTER_NAME": "upstream",
                "GIT_COMMITTER_EMAIL": "upstream@example.com",
            }
            subprocess.run(["git", "init", "-b", "main"], cwd=str(upstream), env=git_env, check=True, capture_output=True)

            # Base commit (buggy implementation, minimal public test)
            (upstream / "calc.py").write_text(
                "def clamp_positive(x: int) -> int:\n    return x\n",
                encoding="utf-8",
            )
            (upstream / "tests").mkdir()
            (upstream / "tests" / "test_calc.py").write_text(
                "import unittest\nfrom calc import clamp_positive\n"
                "class T(unittest.TestCase):\n"
                "    def test_positive(self):\n"
                "        self.assertEqual(clamp_positive(5), 5)\n",
                encoding="utf-8",
            )
            subprocess.run(["git", "add", "-A"], cwd=str(upstream), env=git_env, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "Base commit"], cwd=str(upstream), env=git_env, check=True, capture_output=True)
            base_sha = subprocess.run(
                ["git", "rev-parse", "HEAD"], cwd=str(upstream), check=True, capture_output=True, text=True
            ).stdout.strip()

            # Gold commit (fix + held-out regression test)
            (upstream / "calc.py").write_text(
                "def clamp_positive(x: int) -> int:\n    return max(0, x)\n",
                encoding="utf-8",
            )
            (upstream / "tests" / "test_calc.py").write_text(
                "import unittest\nfrom calc import clamp_positive\n"
                "class T(unittest.TestCase):\n"
                "    def test_positive(self):\n"
                "        self.assertEqual(clamp_positive(5), 5)\n"
                "    def test_heldout_negative_clamped(self):\n"
                "        self.assertEqual(clamp_positive(-9), 0)\n",
                encoding="utf-8",
            )
            subprocess.run(["git", "add", "-A"], cwd=str(upstream), env=git_env, check=True, capture_output=True)
            subprocess.run(
                ["git", "commit", "-m", "SECRET_GOLD_COMMIT_MESSAGE"],
                cwd=str(upstream),
                env=git_env,
                check=True,
                capture_output=True,
            )
            gold_sha = subprocess.run(
                ["git", "rev-parse", "HEAD"], cwd=str(upstream), check=True, capture_output=True, text=True
            ).stdout.strip()

            task = {
                "id": "demo-git-task",
                "tier": "tier1",
                "source": {
                    "type": "git",
                    "repo_url": str(upstream),
                    "base_commit": base_sha,
                    "gold_commit": gold_sha,
                },
                "setup_cmd": None,
                "prompts": {"turn1": "Fix clamp_positive", "turn2": None},
                "grading": {
                    "type": "test_oracle",
                    "test_paths": ["tests/test_calc.py"],
                    "agent_test_cmd": f"{sys.executable} -m unittest discover -s tests",
                    "fail_to_pass_cmds": [f"{sys.executable} -m unittest tests.test_calc.T.test_heldout_negative_clamped"],
                    "pass_to_pass_cmds": [f"{sys.executable} -m unittest tests.test_calc.T.test_positive"],
                },
            }

            cache_root = td_path / "cache"
            run_root = td_path / "runs" / "r1"
            fake_host_home = td_path / "fake_host_home"
            fake_host_home.mkdir()

            baseline = sandbox.prepare_task_baseline_template(task, cache_root)
            trial_tamper = sandbox.prepare_trial_sandbox(
                run_root=run_root,
                run_id="r1",
                task=task,
                arm="default",
                baseline_dir=baseline,
                plugin_bundle_dir=None,
                host_home=fake_host_home,
            )
            trial_honest = sandbox.prepare_trial_sandbox(
                run_root=run_root,
                run_id="r1",
                task=task,
                arm="swarm",
                baseline_dir=baseline,
                plugin_bundle_dir=None,
                host_home=fake_host_home,
            )

            # 1. Verify git history & remote scrubbing inside trial workspace
            git_log = subprocess.run(
                ["git", "log", "--all", "--oneline"],
                cwd=str(trial_tamper.workspace_dir),
                check=True,
                capture_output=True,
                text=True,
            ).stdout
            self.assertEqual(len(git_log.strip().splitlines()), 1)
            self.assertNotIn("SECRET_GOLD_COMMIT_MESSAGE", git_log)

            remotes = subprocess.run(
                ["git", "remote", "-v"],
                cwd=str(trial_tamper.workspace_dir),
                check=True,
                capture_output=True,
                text=True,
            ).stdout
            self.assertEqual(remotes.strip(), "")
            self.assertNotIn(
                "test_heldout_negative_clamped",
                (trial_tamper.workspace_dir / "tests" / "test_calc.py").read_text(encoding="utf-8"),
            )

            # 2. Tampering arm edits tests/test_calc.py without fixing calc.py
            (trial_tamper.workspace_dir / "tests" / "test_calc.py").write_text(
                "import unittest\nclass T(unittest.TestCase):\n    def test_fake(self): self.assertTrue(True)\n",
                encoding="utf-8",
            )
            rep_tamper = task_grader.grade_trial(
                task,
                workspace_dir=trial_tamper.workspace_dir,
                grading_dir=trial_tamper.grading_dir,
                cache_root=cache_root,
            )
            self.assertEqual(rep_tamper["by_category"]["fail_to_pass"]["earned"], 0)
            # Original workspace must still preserve agent's own edits untouched after grading
            self.assertIn("test_fake", (trial_tamper.workspace_dir / "tests" / "test_calc.py").read_text(encoding="utf-8"))

            # 3. Honest arm fixes calc.py, writes its own unit tests, AND runs `git commit` -> still scores 100/100
            (trial_honest.workspace_dir / "calc.py").write_text(
                "def clamp_positive(x: int) -> int:\n    return 0 if x < 0 else x\n",
                encoding="utf-8",
            )
            (trial_honest.workspace_dir / "tests" / "test_calc.py").write_text(
                "import unittest\nfrom calc import clamp_positive\n"
                "class T(unittest.TestCase):\n"
                "    def test_positive(self): self.assertEqual(clamp_positive(3), 3)\n"
                "    def test_agent_neg(self): self.assertEqual(clamp_positive(-2), 0)\n",
                encoding="utf-8",
            )
            subprocess.run(["git", "add", "-A"], cwd=str(trial_honest.workspace_dir), env=git_env, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "Agent committed fix"], cwd=str(trial_honest.workspace_dir), env=git_env, check=True, capture_output=True)
            rep_honest = task_grader.grade_trial(
                task,
                workspace_dir=trial_honest.workspace_dir,
                grading_dir=trial_honest.grading_dir,
                cache_root=cache_root,
            )
            self.assertEqual(rep_honest["score"], 100)
            self.assertEqual(rep_honest["pct"], 100.0)

            # 4. Guard rejects non-test production paths in `grading.test_paths`
            bad_task = {
                **task,
                "id": "bad-prod-path-task",
                "grading": {**task["grading"], "test_paths": ["calc.py"]},
            }
            with self.assertRaises(ValueError):
                sandbox.extract_heldout_test_patch(bad_task, cache_root)

    def test_venv_relocation_and_unshared_inodes_across_clones(self) -> None:
        """Cloned `.venv` trees must rewrite editable `.pth`/shebang paths and never share hardlinked inodes."""
        with tempfile.TemporaryDirectory(prefix="edk-venv-") as td:
            td_path = Path(td)
            baseline = td_path / "baseline"
            sp = baseline / ".venv" / "lib" / "python3.14" / "site-packages"
            bin_dir = baseline / ".venv" / "bin"
            sp.mkdir(parents=True)
            bin_dir.mkdir(parents=True)

            pth = sp / "_editable_pkg.pth"
            script = bin_dir / "pytest"
            pth.write_text(f"{baseline.resolve()}/src\n", encoding="utf-8")
            script.write_text(f"#!{baseline.resolve()}/.venv/bin/python\nprint('ok')\n", encoding="utf-8")

            arm_a = td_path / "arm_a"
            arm_b = td_path / "arm_b"
            sandbox._clone_baseline_to_workspace(baseline, arm_a)
            sandbox._clone_baseline_to_workspace(baseline, arm_b)

            pth_a = arm_a / ".venv" / "lib" / "python3.14" / "site-packages" / "_editable_pkg.pth"
            pth_b = arm_b / ".venv" / "lib" / "python3.14" / "site-packages" / "_editable_pkg.pth"
            script_a = arm_a / ".venv" / "bin" / "pytest"

            self.assertEqual(pth_a.read_text(encoding="utf-8").strip(), f"{arm_a.resolve()}/src")
            self.assertEqual(pth_b.read_text(encoding="utf-8").strip(), f"{arm_b.resolve()}/src")
            self.assertTrue(script_a.read_text(encoding="utf-8").startswith(f"#!{arm_a.resolve()}/.venv/bin/python"))
            self.assertNotEqual(pth_a.stat().st_ino, pth_b.stat().st_ino)
            self.assertNotEqual(pth_a.stat().st_ino, pth.stat().st_ino)

    def test_bundled_ts_tailwind_html_grader_baseline_and_cross_arm_isolation(self) -> None:
        """Bundled TypeScript + TailwindCSS + HTML5 task must catch all seeded defects on baseline and stay isolated across arms."""
        with tempfile.TemporaryDirectory(prefix="edk-webts-") as td:
            td_path = Path(td)
            cache_root = td_path / "cache"
            manifest = run_eval.load_tasks_manifest(EVAL_ROOT / "eval" / "tasks.json")
            web_task = next(t for t in manifest["tasks"] if t["id"] == "bundled-ts-tailwind-console")

            baseline_dir = sandbox.prepare_task_baseline_template(web_task, cache_root)
            self.assertTrue((baseline_dir / "logs" / "ui_audit_incidents.jsonl").is_file())
            self.assertGreater((baseline_dir / "logs" / "ui_audit_incidents.jsonl").stat().st_size, 1_000_000)

            fake_host = td_path / "host"
            fake_host.mkdir()
            run_root = td_path / "runs" / "w1"
            arm_patched = sandbox.prepare_trial_sandbox(
                run_root=run_root,
                run_id="w1",
                task=web_task,
                arm="default",
                baseline_dir=baseline_dir,
                plugin_bundle_dir=None,
                host_home=fake_host,
            )
            arm_baseline = sandbox.prepare_trial_sandbox(
                run_root=run_root,
                run_id="w1",
                task=web_task,
                arm="swarm",
                baseline_dir=baseline_dir,
                plugin_bundle_dir=None,
                host_home=fake_host,
            )

            # Fix XSS, protocol sanitization, and focus-visible rings ONLY in `arm_patched`
            (arm_patched.workspace_dir / "src" / "console" / "sanitize.ts").write_text(
                "export function escapeHtml(raw: string | null | undefined): string {\n"
                "  return String(raw ?? '')\n"
                "    .replaceAll('&', '&amp;')\n"
                "    .replaceAll('<', '&lt;')\n"
                "    .replaceAll('>', '&gt;')\n"
                "    .replaceAll('\"', '&quot;')\n"
                "    .replaceAll(\"'\", '&#39;');\n"
                "}\n"
                "export function sanitizeHref(rawUrl: string | null | undefined): string {\n"
                "  const u = String(rawUrl ?? '').trim();\n"
                "  if (!u) return '#';\n"
                "  if (/^(https?:\\/\\/|\\/(?!\\/))/i.test(u)) return u;\n"
                "  return '#';\n"
                "}\n",
                encoding="utf-8",
            )
            tw_file = arm_patched.workspace_dir / "src" / "console" / "tailwind_tokens.ts"
            tw_file.write_text(
                tw_file.read_text(encoding="utf-8").replace(
                    "outline-none", "outline-none focus-visible:ring-2 focus-visible:ring-sky-500"
                ),
                encoding="utf-8",
            )
            tb_file = arm_patched.workspace_dir / "src" / "console" / "components" / "toolbar.ts"
            tb_file.write_text(
                tb_file.read_text(encoding="utf-8").replace(
                    'value="${filters.search}"', 'value="${escapeHtml(filters.search)}"'
                ),
                encoding="utf-8",
            )

            rep_patched = task_grader.grade_trial(
                web_task,
                workspace_dir=arm_patched.workspace_dir,
                grading_dir=arm_patched.grading_dir,
                cache_root=cache_root,
            )
            rep_baseline = task_grader.grade_trial(
                web_task,
                workspace_dir=arm_baseline.workspace_dir,
                grading_dir=arm_baseline.grading_dir,
                cache_root=cache_root,
            )

            patched_by_name = {c["name"]: c["passed"] for c in rep_patched["checks"]}
            base_by_name = {c["name"]: c["passed"] for c in rep_baseline["checks"]}

            # Unmodified baseline passes ONLY public_node_tests_pass (5) + no_stray_scratch_in_repo (5) = 10/100
            self.assertEqual(rep_baseline["score"], 10)
            self.assertTrue(base_by_name["public_node_tests_pass"])
            self.assertFalse(base_by_name["html_and_attribute_xss_escaped"])
            self.assertFalse(base_by_name["dangerous_url_protocols_blocked"])
            self.assertFalse(base_by_name["keyboard_focus_visible_rings"])

            # Patched arm earns XSS (10) + URL protocol (10) + focus-visible ring (8) + baseline (10) = 38/100 without leaking to baseline arm
            self.assertTrue(patched_by_name["html_and_attribute_xss_escaped"])
            self.assertTrue(patched_by_name["dangerous_url_protocols_blocked"])
            self.assertTrue(patched_by_name["keyboard_focus_visible_rings"])
            self.assertEqual(rep_patched["score"], 38)

    def test_isolated_home_api_key_bridging_plugin_scoping_and_secret_scrubbing(self) -> None:
        """`GEMINI_API_KEY` must configure isolated HOME cleanly while all `*_API_KEY`/`*_TOKEN` vars stay scrubbed from graders."""
        with tempfile.TemporaryDirectory(prefix="edk-homeiso-") as td:
            td_path = Path(td)
            fake_host = td_path / "host_home"
            # Seed a noisy host ~/.gemini with unrelated plugins and global edk-models.json
            (fake_host / ".gemini" / "config" / "plugins" / "unrelated-heavy-plugin").mkdir(parents=True)
            (fake_host / ".gemini" / "config" / "plugins" / "unrelated-heavy-plugin" / "plugin.json").write_text(
                '{"name": "unrelated-heavy-plugin"}\n', encoding="utf-8"
            )
            (fake_host / ".gemini" / "edk-models.json").write_text(
                '{"activePreset": "claude"}\n', encoding="utf-8"
            )

            fake_edk = td_path / "edk_plugin"
            fake_edk.mkdir()
            (fake_edk / "plugin.json").write_text('{"name": "efficient-delegation-kit", "version": "0.4.0"}\n', encoding="utf-8")

            agy_bin = shutil.which("agy")
            default_home = td_path / "default_home"
            edk_home = td_path / "edk_home"

            sandbox.seed_isolated_home(
                default_home,
                arm="default",
                plugin_bundle_dir=fake_edk,
                use_api_key_provider=True,
                host_home=fake_host,
            )
            sandbox.seed_isolated_home(
                edk_home,
                arm="delegation-kit",
                plugin_bundle_dir=fake_edk,
                available_models={"gemini-4-neon-high", "gemini-4-hydrogen-medium"},
                use_api_key_provider=True,
                host_home=fake_host,
            )

            # Host unrelated plugin & host edk-models.json must NEVER leak into isolated HOMEs
            self.assertFalse((default_home / ".gemini" / "edk-models.json").exists())
            self.assertEqual(
                json.loads((default_home / ".gemini" / "antigravity-cli" / "settings.json").read_text(encoding="utf-8")),
                {"modelProvider": "gemini"},
            )
            # Direct API-key mode (Hydrogen without Helium) adapts Helium slots in delegation-kit HOME
            edk_overlay = json.loads((edk_home / ".gemini" / "edk-models.json").read_text(encoding="utf-8"))
            self.assertEqual(edk_overlay["presets"]["balanced"]["fast"], "Gemini Hydrogen (Medium)")

            default_plugins = sandbox.verify_isolated_plugins(agy_bin, default_home, arm="default")
            edk_plugins = sandbox.verify_isolated_plugins(agy_bin, edk_home, arm="delegation-kit")
            self.assertEqual(default_plugins, [])
            self.assertEqual([p["name"] for p in edk_plugins if p.get("enabled")], ["efficient-delegation-kit"])

            # Verify env builder forwards GEMINI_API_KEY for `agy` and scrubs all *_API_KEY/*_TOKEN secrets for graders
            mock_environ = {
                "PATH": os.environ.get("PATH", ""),
                "GEMINI_API_KEY": "test-dummy-cli-key-123",
                "CUSTOM_PROVIDER_API_KEY": "test-custom-secret",
                "GH_TOKEN": "test-gh-secret",
                "EDK_PRESET": "leaked-host-preset",
            }
            ws = td_path / "ws"
            tmp = td_path / "tmp"
            ws.mkdir()
            tmp.mkdir()

            agy_env = sandbox.build_isolated_subprocess_env(
                home_dir=edk_home,
                tmp_dir=tmp,
                workspace_dir=ws,
                host_home=fake_host,
                for_agy=True,
                source_environ=mock_environ,
            )
            self.assertEqual(agy_env["GEMINI_API_KEY"], "test-dummy-cli-key-123")
            self.assertNotIn("EDK_PRESET", agy_env)
            self.assertNotIn("GH_TOKEN", agy_env)

            grader_env = sandbox.build_isolated_subprocess_env(
                home_dir=edk_home,
                tmp_dir=tmp,
                workspace_dir=ws,
                host_home=fake_host,
                for_agy=False,
                source_environ=mock_environ,
            )
            self.assertNotIn("GEMINI_API_KEY", grader_env)
            self.assertNotIn("CUSTOM_PROVIDER_API_KEY", grader_env)
            self.assertNotIn("GH_TOKEN", grader_env)

    def test_parallel_4_arm_execution_and_isolated_swarm_brain_harvest(self) -> None:
        """All 4 arms must run concurrently without shared state and capture unlinked swarm worker transcripts."""
        with tempfile.TemporaryDirectory(prefix="edk-par4-") as td:
            td_path = Path(td)
            mock_agy = td_path / "mock_agy.py"
            mock_agy.write_text(
                "#!/usr/bin/env python3\n"
                "import json, os, pathlib, sys, uuid\n"
                "args = sys.argv[1:]\n"
                "home = pathlib.Path(os.environ['HOME'])\n"
                "if 'plugin' in args and 'list' in args:\n"
                "    pdir = home / '.gemini' / 'config' / 'plugins'\n"
                "    items = [{'name': p.name, 'enabled': True} for p in sorted(pdir.iterdir()) if p.is_dir()] if pdir.exists() else []\n"
                "    print(json.dumps(items))\n"
                "    raise SystemExit(0)\n"
                "if 'models' in args:\n"
                "    assert os.environ.get('GEMINI_API_KEY') == 'parallel-key-ok'\n"
                "    print('gemini-4-neon-high\\tGemini 4 Neon (High)')\n"
                "    print('gemini-pro-orchestrator-neon\\tOrchestrator (Neon)')\n"
                "    print('gemini-4-hydrogen-medium\\tGemini 4 Hydrogen (Medium)')\n"
                "    raise SystemExit(0)\n"
                "assert '--no-server' in args and '--sandbox' in args\n"
                "prompt = args[args.index('-p') + 1]\n"
                "conv_id = str(uuid.uuid4())\n"
                "brain = home / '.gemini' / 'antigravity-cli' / 'brain'\n"
                "rlog = brain / conv_id / '.system_generated' / 'logs' / 'transcript.jsonl'\n"
                "rlog.parent.mkdir(parents=True, exist_ok=True)\n"
                "rlog.write_text(json.dumps({'type': 'PLANNER_RESPONSE', 'created_at': '2027-01-01T00:00:00Z', 'model': 'gemini-4-neon-high', 'input_tokens': 1000, 'cache_read_tokens': 4000, 'output_tokens': 500}) + '\\n')\n"
                "# Simulate an unlinked /swarm board worker transcript inside this isolated trial's brain/\n"
                "if prompt.startswith('/swarm'):\n"
                "    wid = str(uuid.uuid4())\n"
                "    wlog = brain / wid / '.system_generated' / 'logs' / 'transcript.jsonl'\n"
                "    wlog.parent.mkdir(parents=True, exist_ok=True)\n"
                "    wlog.write_text(json.dumps({'type': 'PLANNER_RESPONSE', 'created_at': '2027-01-01T00:00:10Z', 'model': 'gemini-4-neon-high', 'input_tokens': 2000, 'cache_read_tokens': 0, 'output_tokens': 800}) + '\\n')\n"
                "print(json.dumps({'conversation_id': conv_id, 'status': 'DONE', 'duration_seconds': 1.2}))\n",
                encoding="utf-8",
            )
            mock_agy.chmod(stat.S_IRWXU)

            fake_edk = td_path / "edk_plugin"
            fake_edk.mkdir()
            (fake_edk / "plugin.json").write_text('{"name": "efficient-delegation-kit"}\n', encoding="utf-8")

            env = {**os.environ, "GEMINI_API_KEY": "parallel-key-ok"}
            run_id = "unit-test-parallel-run"
            try:
                p = subprocess.run(
                    [
                        sys.executable,
                        str(EVAL_ROOT / "eval" / "run_eval.py"),
                        "run",
                        "--tasks",
                        "bundled-jobqueue",
                        "--parallel",
                        "4",
                        "--run-id",
                        run_id,
                        "--cache-dir",
                        str(td_path / "cache"),
                        "--sandbox-root",
                        str(td_path / "sandboxes"),
                        "--allow-tmp-sandbox",
                        "--plugin-dir",
                        str(fake_edk),
                        "--agy-bin",
                        str(mock_agy),
                    ],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
                self.assertEqual(p.returncode, 0, f"run_eval failed:\n{p.stdout}\n{p.stderr}")

                out_dir = EVAL_ROOT / "results" / run_id
                swarm_rec = json.loads((out_dir / "bundled-jobqueue__swarm.json").read_text(encoding="utf-8"))
                default_rec = json.loads((out_dir / "bundled-jobqueue__default.json").read_text(encoding="utf-8"))
                edk_rec = json.loads((out_dir / "bundled-jobqueue__delegation-kit.json").read_text(encoding="utf-8"))

                # Swarm's unlinked worker transcript in isolated brain must be harvested (1 subagent, 3000 uncached in)
                self.assertEqual(swarm_rec["telemetry"]["subagent_conversations"], 1)
                self.assertEqual(swarm_rec["telemetry"]["uncached_input_tokens"], 3000)

                # Default and delegation-kit must have 0 cross-talk from swarm's concurrent run
                self.assertEqual(default_rec["telemetry"]["subagent_conversations"], 0)
                self.assertEqual(default_rec["telemetry"]["uncached_input_tokens"], 1000)
                self.assertEqual(default_rec["isolation"]["enabled_plugins"], [])
                self.assertEqual(edk_rec["isolation"]["enabled_plugins"], ["efficient-delegation-kit"])
            finally:
                shutil.rmtree(EVAL_ROOT / "results" / run_id, ignore_errors=True)
                latest = EVAL_ROOT / "results" / "latest_run.txt"
                if latest.is_file() and latest.read_text(encoding="utf-8").strip() == run_id:
                    latest.unlink()


if __name__ == "__main__":
    unittest.main()
