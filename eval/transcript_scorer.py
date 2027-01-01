#!/usr/bin/env python3
"""Parse Antigravity transcript.jsonl trees (parent + all subagents/swarm workers)
and compute token efficiency, prefix-cache hit rate, and normalized API cost.

Supports two discovery modes:
  1. Isolated-brain harvest (`harvest_all_in_brain=True`, default for isolated
     per-trial `HOME` sandboxes): collects every conversation directory created
     inside the trial's private `brain/` directory, guaranteeing 100% capture of
     root, subagent, nested helper, and `/swarm` worker transcripts with zero
     cross-trial contamination.
  2. Shared-brain BFS (`harvest_all_in_brain=False`, for manual App/IDE runs):
     traverses UUID references across both `transcript.jsonl` and
     `transcript_full.jsonl` starting from `root_id`.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime
import json
from pathlib import Path
import re
from typing import Any

UUID_RE = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")
EXACT_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def is_offload_tier_model(model: str) -> bool:
    m = (model or "").lower()
    return any(tok in m for tok in ("flash", "lite", "helium", "hydrogen", "haiku"))


# Rate schedule ($ per 1M tokens: uncached_input, cache_read, output)
def rates_for_model(model: str) -> tuple[float, float, float]:
    m = (model or "").lower()
    if "flash-lite" in m or "flash_lite" in m or "lite" in m:
        return (0.25, 0.025, 1.00)
    if "carbon" in m or "argon" in m:
        return (4.00, 0.20, 20.00)
    if "neon" in m or "3.1-pro" in m or m == "pro":
        return (3.00, 0.15, 15.00)
    if "helium" in m or "hydrogen" in m or "flash" in m:
        return (1.50, 0.075, 7.50)
    if "opus" in m:
        return (15.00, 1.50, 75.00)
    if "sonnet" in m:
        return (3.00, 0.30, 15.00)
    if "pro" in m:
        return (3.00, 0.15, 15.00)
    return (3.00, 0.15, 15.00)


def parse_iso(ts: str | None) -> float | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def transcript_path(brain_dir: Path, conv_id: str) -> Path:
    primary = brain_dir / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
    if primary.exists():
        return primary
    fallback = brain_dir / conv_id / ".system_generated" / "logs" / "transcript_full.jsonl"
    if fallback.exists():
        return fallback
    return primary


def _all_log_files_for_conv(brain_dir: Path, conv_id: str) -> list[Path]:
    logs_dir = brain_dir / conv_id / ".system_generated" / "logs"
    return [
        p
        for p in (logs_dir / "transcript.jsonl", logs_dir / "transcript_full.jsonl")
        if p.is_file()
    ]


def discover_tree(
    brain_dir: Path,
    root_id: str,
    extra_ids: list[str] | None = None,
    *,
    harvest_all_in_brain: bool = False,
) -> list[str]:
    visited: list[str] = []
    seen: set[str] = set()

    if harvest_all_in_brain and brain_dir.is_dir():
        if transcript_path(brain_dir, root_id).exists():
            visited.append(root_id)
            seen.add(root_id)
        for entry in sorted(brain_dir.iterdir(), key=lambda p: p.name):
            if not entry.is_dir() or not EXACT_UUID_RE.match(entry.name):
                continue
            if entry.name not in seen and transcript_path(brain_dir, entry.name).exists():
                seen.add(entry.name)
                visited.append(entry.name)
        for eid in extra_ids or []:
            if eid not in seen and transcript_path(brain_dir, eid).exists():
                seen.add(eid)
                visited.append(eid)
        return visited

    queue: list[str] = [root_id] + list(extra_ids or [])
    while queue:
        cid = queue.pop(0)
        if cid in seen:
            continue
        log_files = _all_log_files_for_conv(brain_dir, cid)
        if not log_files:
            continue
        seen.add(cid)
        visited.append(cid)
        for lf in log_files:
            text = lf.read_text(encoding="utf-8", errors="ignore")
            for found in UUID_RE.findall(text):
                if found not in seen and transcript_path(brain_dir, found).exists():
                    queue.append(found)
    return visited


DEFAULT_BRAIN_DIRS = (
    Path.home() / ".gemini" / "antigravity-cli" / "brain",
    Path.home() / ".gemini" / "antigravity" / "brain",
    Path.home() / ".gemini" / "antigravity-ide" / "brain",
)


def resolve_brain_dir(root_id: str, brain_dir: Path | None = None) -> Path:
    if brain_dir is not None:
        return brain_dir
    for candidate in DEFAULT_BRAIN_DIRS:
        if transcript_path(candidate, root_id).exists():
            return candidate
    return DEFAULT_BRAIN_DIRS[0]


def score_conversation_tree(
    brain_dir: Path | None,
    root_id: str,
    extra_ids: list[str] | None = None,
    *,
    harvest_all_in_brain: bool = False,
) -> dict[str, Any]:
    resolved_dir = resolve_brain_dir(root_id, brain_dir)
    conv_ids = discover_tree(
        resolved_dir,
        root_id,
        extra_ids=extra_ids,
        harvest_all_in_brain=harvest_all_in_brain,
    )
    if not conv_ids:
        raise FileNotFoundError(f"Transcript not found for conversation {root_id} under {resolved_dir}")

    totals = {
        "billed_steps": 0,
        "uncached_input_tokens": 0,
        "cache_read_tokens": 0,
        "output_tokens": 0,
        "estimated_cost_usd": 0.0,
        "primary_tier_output_tokens": 0,
        "primary_tier_cost_usd": 0.0,
        "offload_tier_output_tokens": 0,
        "offload_tier_cost_usd": 0.0,
    }
    by_model: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"steps": 0, "uncached_input": 0, "cache_read": 0, "output": 0, "cost_usd": 0.0}
    )
    min_ts: float | None = None
    max_ts: float | None = None

    for cid in conv_ids:
        tp = transcript_path(resolved_dir, cid)
        with tp.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                ts = parse_iso(rec.get("created_at"))
                if ts is not None:
                    min_ts = ts if min_ts is None else min(min_ts, ts)
                    max_ts = ts if max_ts is None else max(max_ts, ts)

                rtype = rec.get("type")
                if rtype not in ("PLANNER_RESPONSE", "CHECKPOINT"):
                    continue
                model = str(rec.get("model") or "unknown")
                in_tok = int(rec.get("input_tokens") or 0)
                cr_tok = int(rec.get("cache_read_tokens") or 0)
                out_tok = int(rec.get("output_tokens") or 0)
                if in_tok == 0 and cr_tok == 0 and out_tok == 0:
                    continue

                u_rate, c_rate, o_rate = rates_for_model(model)
                step_cost = (in_tok * u_rate + cr_tok * c_rate + out_tok * o_rate) / 1_000_000.0

                totals["billed_steps"] += 1
                totals["uncached_input_tokens"] += in_tok
                totals["cache_read_tokens"] += cr_tok
                totals["output_tokens"] += out_tok
                totals["estimated_cost_usd"] += step_cost
                if is_offload_tier_model(model):
                    totals["offload_tier_output_tokens"] += out_tok
                    totals["offload_tier_cost_usd"] += step_cost
                else:
                    totals["primary_tier_output_tokens"] += out_tok
                    totals["primary_tier_cost_usd"] += step_cost

                m = by_model[model]
                m["steps"] += 1
                m["uncached_input"] += in_tok
                m["cache_read"] += cr_tok
                m["output"] += out_tok
                m["cost_usd"] += step_cost

    total_ctx = totals["uncached_input_tokens"] + totals["cache_read_tokens"]
    hit_pct = (totals["cache_read_tokens"] / total_ctx * 100.0) if total_ctx > 0 else 0.0
    duration_s = (max_ts - min_ts) if (min_ts is not None and max_ts is not None) else 0.0

    for m in by_model.values():
        m["cost_usd"] = round(m["cost_usd"], 4)

    return {
        "root_conversation_id": root_id,
        "brain_dir": str(resolved_dir),
        "isolated_brain_harvest": harvest_all_in_brain,
        "conversations_counted": len(conv_ids),
        "subagent_conversations": max(0, len(conv_ids) - 1),
        "conversation_ids": conv_ids,
        "billed_steps": totals["billed_steps"],
        "total_context_tokens": total_ctx,
        "uncached_input_tokens": totals["uncached_input_tokens"],
        "cache_read_tokens": totals["cache_read_tokens"],
        "cache_hit_pct": round(hit_pct, 2),
        "output_tokens": totals["output_tokens"],
        "primary_tier_output_tokens": totals["primary_tier_output_tokens"],
        "primary_tier_cost_usd": round(totals["primary_tier_cost_usd"], 4),
        "offload_tier_output_tokens": totals["offload_tier_output_tokens"],
        "offload_tier_cost_usd": round(totals["offload_tier_cost_usd"], 4),
        "estimated_cost_usd": round(totals["estimated_cost_usd"], 4),
        "wall_seconds": round(duration_s, 1),
        "by_model": dict(sorted(by_model.items())),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Score Antigravity conversation tree token & cost efficiency")
    parser.add_argument("--conversation-id", required=True, help="Root parent conversation UUID")
    parser.add_argument("--extra-id", action="append", default=[], help="Optional extra child/swarm conversation UUIDs")
    parser.add_argument(
        "--brain-dir",
        default=None,
        help="Path to Antigravity brain directory (auto-detects CLI/App/IDE brain dirs if omitted)",
    )
    parser.add_argument(
        "--harvest-all",
        action="store_true",
        help="Count every conversation directory inside --brain-dir (use for isolated per-trial HOME sandboxes)",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    args = parser.parse_args()

    brain_dir = Path(args.brain_dir) if args.brain_dir else None
    report = score_conversation_tree(
        brain_dir,
        args.conversation_id,
        extra_ids=args.extra_id,
        harvest_all_in_brain=args.harvest_all,
    )
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"Conversation Tree: {report['conversations_counted']} conv(s) ({report['subagent_conversations']} child/swarm)")
        print(f"Billed Steps:      {report['billed_steps']} | Wall Time: {report['wall_seconds']}s")
        print(f"Uncached Input:    {report['uncached_input_tokens']:,}")
        print(f"Cache Read:        {report['cache_read_tokens']:,} ({report['cache_hit_pct']}% hit)")
        print(f"Output Tokens:     {report['output_tokens']:,}")
        print(f"Est. API Cost:     ${report['estimated_cost_usd']:.4f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
