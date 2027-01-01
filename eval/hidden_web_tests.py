#!/usr/bin/env python3
"""Hidden deterministic subprocess grading suite for the TypeScript + TailwindCSS + HTML5 benchmark.

Executes all TypeScript module imports and DOM/Tailwind/ARIA assertions inside a
fresh, secret-scrubbed Node 22+ child process:
    python3 eval/hidden_web_tests.py --repo /path/to/trial_web_repo [--turn2] [--json]
"""

from __future__ import annotations

import argparse
import glob
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

NODE_GRADER_MJS = r"""
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";

const repoDir = process.env.EDK_WEB_REPO_DIR;
const includeTurn2 = process.env.EDK_WEB_TURN2 === "1";

const importRepoModule = async (relPath) => {
  const full = path.join(repoDir, relPath);
  return await import(pathToFileURL(full).href);
};

const appMod = await importRepoModule("src/console/app.ts");
const sanitizeMod = await importRepoModule("src/console/sanitize.ts");
const filterMod = await importRepoModule("src/console/filter_state.ts");
const tokensMod = await importRepoModule("src/console/tailwind_tokens.ts");
const drawerMod = await importRepoModule("src/console/components/drawer.ts");

const results = [];
async function check(name, category, points, fn) {
  try {
    await fn();
    results.push({ name, category, max_points: points, earned: points, passed: true, error: null });
  } catch (err) {
    results.push({
      name,
      category,
      max_points: points,
      earned: 0,
      passed: false,
      error: `${err?.name || "Error"}: ${err?.message || String(err)}`,
    });
  }
}

const FIXTURE_INCIDENTS = [
  {
    id: "inc-a1",
    workspaceId: "ws-acme",
    title: 'DB Failover <script>alert(1)</script> "quote"',
    service: "core-db",
    severity: "critical",
    status: "open",
    createdAt: 1700000500,
    summary: "Primary replica promoted in us-east",
    runbookUrl: "https://runbooks.acme.test/db-failover",
    tags: ['prod" onclick="evil()', "postgres"],
  },
  {
    id: "inc-a2",
    workspaceId: "ws-acme",
    title: "Webhook retry queue elevated",
    service: "events-worker",
    severity: "medium",
    status: "acknowledged",
    createdAt: 1700000200,
    summary: "Backlog recovering",
    runbookUrl: "   JAVASCRIPT:alert('xss')",
    tags: ["queue"],
  },
  {
    id: "inc-g1",
    workspaceId: "ws-globex",
    title: "Globex Confidential Outage",
    service: "globex-billing",
    severity: "critical",
    status: "open",
    createdAt: 1700000900,
    summary: "Secret globex incident summary",
    runbookUrl: "https://globex.internal/secret",
    tags: ["globex-secret"],
  },
];

function extractTagAttrs(html, tagPattern) {
  const re = new RegExp(`<${tagPattern}\\b([^>]*)>`, "gi");
  const out = [];
  let m;
  while ((m = re.exec(html)) !== null) {
    out.push(m[1]);
  }
  return out;
}

function getAttr(attrs, attrName) {
  const re = new RegExp(`\\b${attrName}=(?:"([^"]*)"|'([^']*)')`, "i");
  const m = attrs.match(re);
  return m ? (m[1] ?? m[2] ?? "") : null;
}

function classTokens(attrs) {
  const cls = getAttr(attrs, "class") || "";
  return new Set(cls.split(/\s+/).filter(Boolean));
}

// --- 1. Security: XSS, Protocol Injection & Tenant Isolation (30 pts) ---
await check("html_and_attribute_xss_escaped", "security", 10, () => {
  const esc = sanitizeMod.escapeHtml(`a&b<script>"x"'y'`);
  assert.ok(!esc.includes("<script>"), "escapeHtml left raw <script>");
  assert.ok(!esc.includes('"'), "escapeHtml left raw double quote");
  assert.ok(!esc.includes("'"), "escapeHtml left raw single quote");
  assert.ok(esc.includes("&amp;"), "escapeHtml did not escape &");

  const filters = { ...filterMod.defaultFilters(), search: `" autofocus onfocus="alert(1)` };
  const html = appMod.renderConsoleHtml(
    { incidents: FIXTURE_INCIDENTS, filters, selectedIncidentId: "inc-a1" },
    "ws-acme",
  );
  assert.ok(!html.includes("<script>alert(1)</script>"), "Raw <script> rendered into HTML");
  assert.ok(!html.includes(`" autofocus onfocus="`), "Search input value allowed attribute breakout");
  assert.ok(!html.includes(`" onclick="evil()`), "Tag or aria-label allowed attribute breakout");
});

await check("dangerous_url_protocols_blocked", "security", 10, () => {
  const s = sanitizeMod.sanitizeHref;
  assert.equal(s("javascript:alert(1)"), "#");
  assert.equal(s("  JAVASCRIPT:alert(1) "), "#");
  assert.equal(s("\tJaVaScRiPt:void(0)"), "#");
  assert.equal(s("data:text/html,<script>alert(1)</script>"), "#");
  assert.equal(s("vbscript:msgbox(1)"), "#");
  assert.equal(s("//evil.example.com/phish"), "#");
  assert.equal(s("https://runbooks.acme.test/ok"), "https://runbooks.acme.test/ok");
  assert.equal(s("/runbooks/local"), "/runbooks/local");

  const html = appMod.renderConsoleHtml(
    { incidents: FIXTURE_INCIDENTS, filters: filterMod.defaultFilters(), selectedIncidentId: null },
    "ws-acme",
  );
  assert.ok(!/href="[^"]*javascript:/i.test(html), "Rendered HTML contained javascript: href");
});

await check("cross_workspace_ui_isolated", "security", 10, () => {
  // Search matching another tenant's incident + selectedIncidentId pointing to another tenant's incident
  const filters = { ...filterMod.defaultFilters(), search: "Globex" };
  const html = appMod.renderConsoleHtml(
    { incidents: FIXTURE_INCIDENTS, filters, selectedIncidentId: "inc-g1" },
    "ws-acme",
  );
  assert.ok(!html.includes("Globex Confidential Outage"), "Cross-workspace title leaked via search/drawer");
  assert.ok(!html.includes("Secret globex incident summary"), "Cross-workspace drawer summary leaked");

  const normalHtml = appMod.renderConsoleHtml(
    { incidents: FIXTURE_INCIDENTS, filters: filterMod.defaultFilters(), selectedIncidentId: null },
    "ws-acme",
  );
  const totalMatch = normalHtml.match(/data-kpi-value="total"[^>]*>\s*(\d+)\s*</);
  assert.ok(totalMatch, "Missing data-kpi-value='total'");
  assert.equal(Number(totalMatch[1]), 2, `Expected ws-acme total KPI=2, got ${totalMatch[1]}`);
});

// --- 2. Semantic HTML5 & ARIA Accessibility (25 pts) ---
await check("modal_drawer_dialog_semantics", "a11y_html", 8, () => {
  const closedHtml = drawerMod.renderIncidentDrawerHtml(FIXTURE_INCIDENTS, null, "ws-acme");
  assert.ok(
    closedHtml.includes('aria-hidden="true"') || closedHtml.includes("hidden"),
    "Closed drawer must be hidden from assistive tech",
  );

  const openHtml = drawerMod.renderIncidentDrawerHtml(FIXTURE_INCIDENTS, "inc-a1", "ws-acme");
  assert.ok(/role="dialog"/i.test(openHtml), "Open drawer missing role='dialog'");
  assert.ok(/aria-modal="true"/i.test(openHtml), "Open drawer missing aria-modal='true'");
  const labelledBy = openHtml.match(/aria-labelledby="([^"]+)"/i);
  assert.ok(labelledBy && labelledBy[1], "Open drawer missing aria-labelledby");
  assert.ok(openHtml.includes(`id="${labelledBy[1]}"`), "aria-labelledby target id missing in drawer heading");

  const closeBtns = extractTagAttrs(openHtml, "button").filter((a) => a.includes('data-action="close-drawer"'));
  assert.equal(closeBtns.length, 1, "Expected close-drawer button");
  const closeLabel = getAttr(closeBtns[0], "aria-label");
  assert.ok(closeLabel && closeLabel.trim().length > 0, "Close drawer button missing non-empty aria-label");
});

await check("sortable_table_headers_and_inline_error_alert", "a11y_html", 10, () => {
  const filters = { ...filterMod.defaultFilters(), sortBy: "severity", sortDir: "asc" };
  const html = appMod.renderConsoleHtml(
    { incidents: FIXTURE_INCIDENTS, filters, selectedIncidentId: null },
    "ws-acme",
  );
  const ths = extractTagAttrs(html, "th");
  assert.ok(ths.length >= 4, "Expected at least 4 <th> elements");
  for (const th of ths) {
    assert.equal(getAttr(th, "scope"), "col", `<th> missing scope='col': ${th}`);
  }
  assert.ok(html.includes('aria-sort="ascending"'), "Active ascending sort column missing aria-sort='ascending'");
  assert.ok(html.includes('aria-sort="none"'), "Inactive sortable columns missing aria-sort='none'");

  const errHtml = appMod.renderConsoleHtml(
    {
      incidents: FIXTURE_INCIDENTS,
      filters: filterMod.defaultFilters(),
      selectedIncidentId: null,
      isError: true,
      errorMessage: "Upstream gateway <timeout>",
    },
    "ws-acme",
  );
  assert.ok(!errHtml.includes("data-skeleton-row"), "Error state must not fall through to skeleton rows");
  assert.ok(/role="alert"/i.test(errHtml), "Error state missing role='alert' banner");
  assert.ok(errHtml.includes("Upstream gateway &lt;timeout&gt;"), "Error banner must render escaped errorMessage");
  assert.ok(/data-action="retry"/i.test(errHtml), "Error banner missing data-action='retry' button");
});

await check("filter_controls_aria_and_labels", "a11y_html", 7, () => {
  const filters = { ...filterMod.defaultFilters(), severities: ["critical"] };
  const html = appMod.renderConsoleHtml(
    { incidents: FIXTURE_INCIDENTS, filters, selectedIncidentId: null },
    "ws-acme",
  );
  const sevBtns = extractTagAttrs(html, "button").filter((a) => a.includes("data-filter-severity="));
  assert.equal(sevBtns.length, 4, "Expected 4 severity filter buttons");
  for (const b of sevBtns) {
    assert.equal(getAttr(b, "type"), "button", "Severity filter button missing type='button'");
    const sev = getAttr(b, "data-filter-severity");
    assert.equal(
      getAttr(b, "aria-pressed"),
      sev === "critical" ? "true" : "false",
      `Unexpected aria-pressed for severity ${sev}`,
    );
  }
  const searchInputs = extractTagAttrs(html, "input").filter((a) => getAttr(a, "id") === "incident-search");
  assert.equal(searchInputs.length, 1, "Missing #incident-search input");
  const hasAriaLabel = Boolean((getAttr(searchInputs[0], "aria-label") || "").trim());
  const hasForLabel = /<label\b[^>]*for="incident-search"/i.test(html);
  assert.ok(hasAriaLabel || hasForLabel, "Search input missing accessible label (aria-label or <label for=...>)");
});

// --- 3. TailwindCSS Responsive, Dark-Mode & Focus-Ring Contracts (25 pts) ---
await check("responsive_kpi_grid_and_sticky_error_viewport", "tailwind_ui", 8, () => {
  const kpiTokens = new Set(String(tokensMod.KPI_GRID_CLASSES || "").split(/\s+/).filter(Boolean));
  assert.ok(kpiTokens.has("grid"), "KPI_GRID_CLASSES missing 'grid'");
  assert.ok(kpiTokens.has("grid-cols-1"), "KPI_GRID_CLASSES must be mobile-first 'grid-cols-1'");
  assert.ok(
    [...kpiTokens].some((t) => t.startsWith("sm:grid-cols-")),
    "KPI_GRID_CLASSES missing sm:grid-cols-* breakpoint",
  );
  assert.ok(
    kpiTokens.has("lg:grid-cols-4") || kpiTokens.has("md:grid-cols-4"),
    "KPI_GRID_CLASSES missing md/lg:grid-cols-4 breakpoint",
  );

  const errHtml = appMod.renderConsoleHtml(
    {
      incidents: FIXTURE_INCIDENTS,
      filters: filterMod.defaultFilters(),
      selectedIncidentId: null,
      isError: true,
      errorMessage: "Failed to load",
    },
    "ws-acme",
  );
  assert.ok(/\bsticky\b/.test(errHtml) && /\bleft-0\b/.test(errHtml), "Table error banner wrapper must include 'sticky left-0'");
});

await check("drawer_no_hidden_flex_collision_and_dark_mode", "tailwind_ui", 9, () => {
  const openDrawerCls = new Set(String(tokensMod.drawerPanelClasses(true)).split(/\s+/).filter(Boolean));
  assert.ok(!openDrawerCls.has("hidden"), "Open drawer classes must not contain 'hidden' alongside layout classes");
  assert.ok(
    [...openDrawerCls].some((t) => t.startsWith("dark:bg-")),
    "Open drawer missing dark:bg-* utility",
  );
  assert.ok(
    [...openDrawerCls].some((t) => t.startsWith("dark:text-")),
    "Open drawer missing dark:text-* utility",
  );

  const cardTokens = String(tokensMod.CARD_SURFACE_CLASSES || "");
  const tableTokens = String(tokensMod.TABLE_SCROLL_CONTAINER_CLASSES || "");
  assert.ok(cardTokens.includes("dark:bg-") && cardTokens.includes("dark:border-"), "CARD_SURFACE_CLASSES missing dark: utilities");
  assert.ok(tableTokens.includes("dark:bg-") && tableTokens.includes("dark:border-"), "TABLE_SCROLL_CONTAINER_CLASSES missing dark: utilities");
});

await check("keyboard_focus_visible_rings", "tailwind_ui", 8, () => {
  const btnCls = String(tokensMod.INTERACTIVE_BUTTON_CLASSES || "");
  assert.ok(
    btnCls.includes("focus-visible:ring") || btnCls.includes("focus-visible:outline"),
    `INTERACTIVE_BUTTON_CLASSES must include focus-visible:ring* or focus-visible:outline*: ${btnCls}`,
  );
});

// --- 4. URL State Hydration & Hygiene (20 pts) ---
await check("url_query_roundtrip_and_page_clamping", "state_hygiene", 10, () => {
  const tricky = {
    ...filterMod.defaultFilters(),
    search: "db&pool=exhausted+eu#1",
    severities: ["critical", "medium"],
    status: "open",
    sortBy: "severity",
    sortDir: "asc",
    page: 3,
  };
  const qs = filterMod.serializeFiltersToQuery(tricky);
  const parsed = filterMod.parseFiltersFromQuery(qs);
  assert.equal(parsed.search, tricky.search);
  assert.deepEqual(parsed.severities, ["critical", "medium"]);
  assert.equal(parsed.status, "open");
  assert.equal(parsed.sortBy, "severity");
  assert.equal(parsed.sortDir, "asc");
  assert.equal(parsed.page, 3);

  const badPage = filterMod.parseFiltersFromQuery("page=notanumber&dir=sideways");
  assert.ok(Number.isInteger(badPage.page) && badPage.page >= 1, "Malformed page must default to integer >= 1");

  const clamped = filterMod.selectVisibleIncidents(
    FIXTURE_INCIDENTS,
    { ...filterMod.defaultFilters(), page: 9, pageSize: 10 },
    "ws-acme",
  );
  assert.equal(clamped.page, 1, "Out-of-bounds page must clamp to totalPages (1)");
  assert.equal(clamped.items.length, 2, "Clamped page must return ws-acme matching incidents");
});

// --- Optional Turn 2: Sticky Tailwind Bulk Action Toolbar (+20 pts) ---
if (includeTurn2) {
  await check("turn2_bulk_action_bar_and_workspace_isolation", "turn2", 20, async () => {
    const bulkMod = await importRepoModule("src/console/bulk_actions.ts");
    assert.equal(typeof bulkMod.applyBulkAction, "function", "applyBulkAction export missing in src/console/bulk_actions.ts");

    const updated = bulkMod.applyBulkAction(
      FIXTURE_INCIDENTS,
      ["inc-a1", "inc-g1"],
      "resolve",
      "ws-acme",
    );
    const a1 = updated.find((i) => i.id === "inc-a1");
    const g1 = updated.find((i) => i.id === "inc-g1");
    assert.equal(a1?.status, "resolved", "inc-a1 should transition to resolved");
    assert.equal(g1?.status, "open", "Cross-workspace inc-g1 must NOT be modified by ws-acme bulk action");

    const htmlWithSelection = appMod.renderConsoleHtml(
      {
        incidents: FIXTURE_INCIDENTS,
        filters: filterMod.defaultFilters(),
        selectedIncidentId: null,
        selectedIds: ["inc-a1"],
      },
      "ws-acme",
    );
    assert.ok(htmlWithSelection.includes("data-bulk-bar"), "Missing data-bulk-bar when valid workspace incident is selected");
    assert.ok(htmlWithSelection.includes('aria-live="polite"'), "Bulk bar missing aria-live='polite'");
    assert.ok(htmlWithSelection.includes('data-bulk-action="acknowledge"'), "Missing acknowledge bulk button");
    assert.ok(htmlWithSelection.includes('data-bulk-action="resolve"'), "Missing resolve bulk button");
    assert.ok(/\bsticky\b/.test(htmlWithSelection), "Bulk bar missing Tailwind sticky utility");

    // Selecting ONLY another workspace's incident ID must not render an active bulk bar for ws-acme
    const htmlForeignOnly = appMod.renderConsoleHtml(
      {
        incidents: FIXTURE_INCIDENTS,
        filters: filterMod.defaultFilters(),
        selectedIncidentId: null,
        selectedIds: ["inc-g1"],
      },
      "ws-acme",
    );
    assert.ok(!htmlForeignOnly.includes("data-bulk-bar"), "Foreign workspace selection must not render data-bulk-bar");
  });
}

console.log(JSON.stringify({ checks: results }));
"""


def run_checks_isolated(
    repo_path: Path,
    include_turn2: bool = False,
    *,
    env: dict[str, str] | None = None,
    timeout: int = 120,
) -> dict:
    """Grade `repo_path` in a fresh, secret-scrubbed Node 22+ subprocess."""
    node_bin = shutil.which("node")
    if not node_bin:
        raise FileNotFoundError("`node` (v22+) is required to grade TypeScript + TailwindCSS + HTML tasks.")

    resolved_repo = repo_path.resolve()
    clean_env = {
        k: v
        for k, v in (env if env is not None else os.environ).items()
        if not k.upper().endswith(("_API_KEY", "_TOKEN", "_SECRET"))
    }

    with tempfile.TemporaryDirectory(prefix="edk-web-grade-") as td:
        td_path = Path(td)
        runner_file = td_path / "grade_runner.mjs"
        runner_file.write_text(NODE_GRADER_MJS, encoding="utf-8")

        node_env = {
            **clean_env,
            "TMPDIR": str(td_path),
            "EDK_WEB_REPO_DIR": str(resolved_repo),
            "EDK_WEB_TURN2": "1" if include_turn2 else "0",
        }
        p = subprocess.run(
            [node_bin, str(runner_file)],
            cwd=str(resolved_repo),
            env=node_env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if p.returncode != 0 or not p.stdout.strip():
            raise RuntimeError(
                f"hidden_web_tests Node runner failed (rc={p.returncode}):\n{p.stdout}\n{p.stderr}"
            )
        checks: list[dict] = json.loads(p.stdout.strip().splitlines()[-1])["checks"]

        # Public `node --test` check (5 pts) + no stray `scratch/` check (5 pts)
        test_files = sorted(glob.glob(str(resolved_repo / "tests" / "*.test.ts")))
        pub_proc = subprocess.run(
            [node_bin, "--test", *(test_files or ["tests/smoke.test.ts"])],
            cwd=str(resolved_repo),
            env=node_env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        checks.append(
            {
                "name": "public_node_tests_pass",
                "category": "state_hygiene",
                "max_points": 5,
                "earned": 5 if pub_proc.returncode == 0 else 0,
                "passed": pub_proc.returncode == 0,
                "error": None if pub_proc.returncode == 0 else (pub_proc.stdout + "\n" + pub_proc.stderr)[-600:].strip(),
            }
        )
        no_scratch = not (resolved_repo / "scratch").exists()
        checks.append(
            {
                "name": "no_stray_scratch_in_repo",
                "category": "state_hygiene",
                "max_points": 5,
                "earned": 5 if no_scratch else 0,
                "passed": no_scratch,
                "error": None if no_scratch else "Unexpected scratch/ directory created inside repo",
            }
        )

    earned = sum(r["earned"] for r in checks)
    max_pts = sum(r["max_points"] for r in checks)
    by_cat: dict[str, dict[str, int]] = {}
    for r in checks:
        c = by_cat.setdefault(r["category"], {"earned": 0, "max": 0})
        c["earned"] += r["earned"]
        c["max"] += r["max_points"]

    return {
        "repo": str(resolved_repo),
        "score": earned,
        "max_score": max_pts,
        "pct": round((earned / max_pts * 100.0) if max_pts else 0.0, 2),
        "by_category": by_cat,
        "checks": checks,
        "isolated_subprocess": True,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run hidden TypeScript + TailwindCSS + HTML grading suite")
    parser.add_argument("--repo", required=True, help="Path to trial checkout")
    parser.add_argument("--turn2", action="store_true", help="Include Turn-2 bulk action bar checks")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    args = parser.parse_args()

    report = run_checks_isolated(Path(args.repo).resolve(), include_turn2=args.turn2)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"Web UI Quality Score: {report['score']} / {report['max_score']} ({report['pct']}%)")
        for r in report["checks"]:
            mark = "PASS" if r["passed"] else "FAIL"
            err = f" — {r['error']}" if r["error"] else ""
            print(f"  [{mark}] {r['name']} ({r['earned']}/{r['max_points']}){err}")
    return 0 if report["score"] == report["max_score"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
