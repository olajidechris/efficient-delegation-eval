from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def summarize_incident_log(log_path: str | Path) -> dict[str, Any]:
    """Summarize counts by level and event type from a JSONL incident log."""
    levels: dict[str, int] = {}
    events: dict[str, int] = {}
    total = 0
    with open(log_path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            total += 1
            lvl = rec.get("level", "UNKNOWN")
            evt = rec.get("event", "unknown")
            levels[lvl] = levels.get(lvl, 0) + 1
            events[evt] = events.get(evt, 0) + 1
    return {"total_lines": total, "levels": levels, "events": events}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="JobQueue diagnostic CLI")
    parser.add_argument("log_file", help="Path to JSONL incident log")
    args = parser.parse_args(argv)
    print(json.dumps(summarize_incident_log(args.log_file), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
