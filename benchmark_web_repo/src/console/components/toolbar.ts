import { escapeHtml } from "../sanitize.ts";
import {
  CARD_SURFACE_CLASSES,
  INTERACTIVE_BUTTON_CLASSES,
  KPI_GRID_CLASSES,
} from "../tailwind_tokens.ts";
import type { FilterState, IncidentRecord, Severity, WorkspaceId } from "../types.ts";

const ALL_SEVERITIES: Severity[] = ["critical", "high", "medium", "low"];

export function renderKpiCardsHtml(
  incidents: IncidentRecord[],
  _callerWorkspaceId: WorkspaceId,
): string {
  // BUG: counts across ALL workspaces instead of scoping to callerWorkspaceId
  const total = incidents.length;
  const openCount = incidents.filter((i) => i.status === "open").length;
  const criticalOpen = incidents.filter((i) => i.severity === "critical" && i.status !== "resolved").length;
  const resolvedCount = incidents.filter((i) => i.status === "resolved").length;

  const cards = [
    { id: "total", label: "Total Incidents", value: total },
    { id: "open", label: "Open Incidents", value: openCount },
    { id: "critical", label: "Active Critical", value: criticalOpen },
    { id: "resolved", label: "Resolved", value: resolvedCount },
  ];

  const itemsHtml = cards
    .map(
      (c) => `
      <article data-kpi="${c.id}" class="${CARD_SURFACE_CLASSES}">
        <p class="text-xs font-medium uppercase tracking-wide text-slate-500 dark:text-slate-400">${escapeHtml(c.label)}</p>
        <p data-kpi-value="${c.id}" class="mt-2 text-2xl font-bold">${c.value}</p>
      </article>`,
    )
    .join("");

  return `<section aria-label="Workspace incident summary" class="${KPI_GRID_CLASSES}">${itemsHtml}</section>`;
}

export function renderFilterToolbarHtml(filters: FilterState): string {
  // BUG: buttons lack type="button" and aria-pressed; search input lacks label/aria-label and proper attribute escaping
  const pills = ALL_SEVERITIES.map((sev) => {
    const active = filters.severities.includes(sev);
    const stateClasses = active
      ? "bg-slate-900 text-white dark:bg-slate-100 dark:text-slate-900"
      : "bg-slate-100 text-slate-700 hover:bg-slate-200 dark:bg-slate-800 dark:text-slate-300";
    return `<button data-filter-severity="${sev}" class="${INTERACTIVE_BUTTON_CLASSES} ${stateClasses}">${sev}</button>`;
  }).join("");

  return `
    <div role="search" class="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
      <div class="flex-1">
        <input
          id="incident-search"
          type="search"
          name="q"
          value="${filters.search}"
          placeholder="Search incidents, services, or tags..."
          class="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900"
        />
      </div>
      <div role="group" aria-label="Filter by severity" class="flex flex-wrap items-center gap-2">
        ${pills}
      </div>
    </div>`;
}
