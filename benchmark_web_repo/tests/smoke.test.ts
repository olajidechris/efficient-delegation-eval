import assert from "node:assert/strict";
import test from "node:test";
import { renderConsoleHtml } from "../src/console/app.ts";
import { defaultFilters } from "../src/console/filter_state.ts";
import type { IncidentRecord } from "../src/console/types.ts";

const SAMPLE_INCIDENTS: IncidentRecord[] = [
  {
    id: "inc-1",
    workspaceId: "ws-acme",
    title: "Checkout latency spike",
    service: "payments-api",
    severity: "critical",
    status: "open",
    createdAt: 1700000100,
    summary: "p99 rose above 2.5s in eu-west-1",
    runbookUrl: "https://runbooks.acme.internal/payments-latency",
    tags: ["latency", "checkout"],
  },
];

test("renders console shell with incident title", () => {
  const html = renderConsoleHtml(
    {
      incidents: SAMPLE_INCIDENTS,
      filters: defaultFilters(),
      selectedIncidentId: null,
    },
    "ws-acme",
  );
  assert.ok(html.includes("Checkout latency spike"));
});
