import { escapeHtml, sanitizeHref } from "../sanitize.ts";
import {
  INTERACTIVE_BUTTON_CLASSES,
  TABLE_ERROR_BANNER_WRAPPER_CLASSES,
  TABLE_SCROLL_CONTAINER_CLASSES,
  severityBadgeClasses,
} from "../tailwind_tokens.ts";
import type { FilterState, IncidentRecord, SortField } from "../types.ts";

export interface TableRenderOptions {
  items: IncidentRecord[];
  filters: FilterState;
  selectedIds?: string[];
  isLoading?: boolean;
  isError?: boolean;
  isRetrying?: boolean;
  errorMessage?: string;
}

const COLUMNS: Array<{ field: SortField; label: string }> = [
  { field: "title", label: "Incident" },
  { field: "severity", label: "Severity" },
  { field: "createdAt", label: "Reported" },
];

export function renderIncidentTableHtml(opts: TableRenderOptions): string {
  const { items, filters, selectedIds = [], isLoading = false, isError = false, errorMessage } = opts;

  // BUG: column headers lack scope="col" and dynamic aria-sort="ascending"|"descending"|"none"
  const headersHtml = COLUMNS.map(
    (col) => `
      <th class="px-4 py-3 text-left text-xs font-semibold uppercase tracking-wider text-slate-600 dark:text-slate-300">
        <button type="button" data-sort-field="${col.field}" class="${INTERACTIVE_BUTTON_CLASSES}">
          ${escapeHtml(col.label)}
        </button>
      </th>`,
  ).join("");

  let bodyContent = "";
  // BUG: when isError is true, falls through to skeleton rows instead of rendering a sticky role="alert" error banner with Retry!
  if (isLoading || isError) {
    bodyContent = Array.from({ length: 4 })
      .map(
        (_, idx) => `
        <tr data-skeleton-row="${idx}" class="animate-pulse border-t border-slate-200">
          <td colspan="5" class="px-4 py-4"><div class="h-4 w-3/4 rounded bg-slate-200"></div></td>
        </tr>`,
      )
      .join("");
    void errorMessage;
    void TABLE_ERROR_BANNER_WRAPPER_CLASSES;
  } else if (items.length === 0) {
    bodyContent = `
      <tr>
        <td colspan="5" class="px-4 py-8 text-center text-sm text-slate-500 dark:text-slate-400">
          No incidents match the active filters.
        </td>
      </tr>`;
  } else {
    bodyContent = items
      .map((inc) => {
        const checked = selectedIds.includes(inc.id) ? " checked" : "";
        const href = sanitizeHref(inc.runbookUrl);
        return `
        <tr data-incident-row="${escapeHtml(inc.id)}" class="border-t border-slate-200 hover:bg-slate-50 dark:border-slate-800 dark:hover:bg-slate-900/60">
          <td class="px-4 py-3">
            <input
              type="checkbox"
              data-select-incident="${escapeHtml(inc.id)}"
              aria-label="Select incident ${escapeHtml(inc.title)}"${checked}
              class="h-4 w-4 rounded border-slate-300"
            />
          </td>
          <td class="px-4 py-3">
            <button type="button" data-open-incident="${escapeHtml(inc.id)}" class="${INTERACTIVE_BUTTON_CLASSES} font-semibold">
              ${escapeHtml(inc.title)}
            </button>
            <p class="text-xs text-slate-500 dark:text-slate-400">${escapeHtml(inc.service)}</p>
          </td>
          <td class="px-4 py-3">
            <span class="${severityBadgeClasses(inc.severity)}">${escapeHtml(inc.severity)}</span>
          </td>
          <td class="px-4 py-3 text-sm text-slate-600 dark:text-slate-300">${new Date(inc.createdAt * 1000).toISOString()}</td>
          <td class="px-4 py-3 text-sm">
            ${inc.runbookUrl ? `<a data-runbook-link="${escapeHtml(inc.id)}" href="${href}" class="underline">Runbook</a>` : ""}
          </td>
        </tr>`;
      })
      .join("");
  }

  return `
    <div class="${TABLE_SCROLL_CONTAINER_CLASSES}">
      <table class="min-w-full divide-y divide-slate-200 dark:divide-slate-800">
        <thead class="sticky top-0 bg-slate-50 dark:bg-slate-900">
          <tr>
            <th scope="col" class="w-10 px-4 py-3"><span class="sr-only">Select</span></th>
            ${headersHtml}
            <th scope="col" class="px-4 py-3 text-left text-xs font-semibold uppercase tracking-wider text-slate-600 dark:text-slate-300">Runbook</th>
          </tr>
        </thead>
        <tbody>${bodyContent}</tbody>
      </table>
    </div>`;
}
