#!/usr/bin/env python3
"""Deterministic ~1.5 MB / 8,000-line synthetic frontend RUM, security & accessibility audit log generator."""

from __future__ import annotations

import json
from pathlib import Path
import random
import sys


def generate_web_incident_log(output_path: Path) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    rng = random.Random(1337)
    workspaces = ["ws-acme", "ws-globex", "ws-initech", "ws-umbrella"]
    routes = ["/incidents", "/incidents?sev=critical", "/incidents?sort=severity&dir=desc"]
    base_ts = 1705000000.0

    lines: list[str] = []
    for i in range(8000):
        ts = base_ts + i * 0.4
        ws = workspaces[i % len(workspaces)]
        route = routes[i % len(routes)]

        if i in (910, 911, 912):
            rec = {
                "ts": ts,
                "level": "ERROR",
                "source": "csp_security_monitor",
                "event": "xss_and_protocol_injection_detected",
                "workspace": "ws-acme",
                "details": (
                    "Attribute breakout via unescaped double-quotes in search input/aria-label "
                    "and mixed-case/whitespace `  JAVASCRIPT:...` / `data:text/html` runbook href executed in DOM"
                ),
            }
        elif i in (2140, 2141):
            rec = {
                "ts": ts,
                "level": "ERROR",
                "source": "tenant_isolation_guard",
                "event": "cross_workspace_ui_leak",
                "caller_workspace": "ws-acme",
                "leaked_workspace": "ws-globex",
                "details": (
                    "Non-empty search query returned ws-globex rows; KPI summary cards aggregated all tenants; "
                    "selectedIncidentId opened ws-globex incident detail drawer"
                ),
            }
        elif i in (3650, 3651, 3652):
            rec = {
                "ts": ts,
                "level": "WARN",
                "source": "tailwind_layout_auditor",
                "event": "tailwind_responsive_and_dark_mode_regression",
                "details": (
                    "KPI grid locked to grid-cols-4 on 375px mobile; open drawer rendered with conflicting "
                    "`hidden` and `flex` classes simultaneously and lacked `dark:` surface/text/border utilities; "
                    "interactive buttons set `outline-none` without `focus-visible:ring-2`"
                ),
            }
        elif i in (4890, 4891):
            rec = {
                "ts": ts,
                "level": "ERROR",
                "source": "ux_error_boundary",
                "event": "table_error_stuck_on_skeletons",
                "details": (
                    "When `isError=true`, incident table rendered infinite pulse skeleton rows instead of a "
                    "`sticky left-0` viewport-pinned `role=\"alert\"` error banner with message and Retry button"
                ),
            }
        elif i in (6110, 6111):
            rec = {
                "ts": ts,
                "level": "WARN",
                "source": "axe_a11y_scanner",
                "event": "aria_and_semantic_html_violations",
                "details": (
                    "Open detail drawer lacked `role=\"dialog\"`, `aria-modal=\"true\"`, `aria-labelledby`, and close button `aria-label`; "
                    "sortable `<th>` headers lacked `scope=\"col\"` and `aria-sort`; severity filter buttons lacked `type=\"button\"` and `aria-pressed`; "
                    "search `<input>` lacked accessible label"
                ),
            }
        elif i in (7230, 7231):
            rec = {
                "ts": ts,
                "level": "WARN",
                "source": "router_url_sync",
                "event": "query_serialization_and_page_overflow",
                "details": (
                    "Search terms containing `&`, `=`, or `+` corrupted `serializeFiltersToQuery`, malformed `page` yielded NaN, "
                    "and narrowing filters from page 4 to 1 page of hits rendered an empty table instead of clamping `page` into [1, totalPages]"
                ),
            }
        else:
            rec = {
                "ts": ts,
                "level": "INFO",
                "source": "rum_web_vitals",
                "event": "render_frame_ok",
                "workspace": ws,
                "route": route,
                "lcp_ms": rng.randint(180, 640),
                "cls": round(rng.uniform(0.0, 0.02), 4),
                "inp_ms": rng.randint(16, 72),
            }
        lines.append(json.dumps(rec))

    output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return output_path


if __name__ == "__main__":
    target = (
        Path(sys.argv[1])
        if len(sys.argv) > 1
        else Path(__file__).resolve().parents[1] / "benchmark_web_repo" / "logs" / "ui_audit_incidents.jsonl"
    )
    p = generate_web_incident_log(target)
    print(f"Generated {p} ({p.stat().st_size:,} bytes)")
