import { escapeHtml, sanitizeHref } from "../sanitize.ts";
import { INTERACTIVE_BUTTON_CLASSES, drawerPanelClasses, severityBadgeClasses } from "../tailwind_tokens.ts";
import type { IncidentRecord, WorkspaceId } from "../types.ts";

export function renderIncidentDrawerHtml(
  incidents: IncidentRecord[],
  selectedIncidentId: string | null,
  _callerWorkspaceId: WorkspaceId,
): string {
  if (!selectedIncidentId) {
    return `<aside aria-hidden="true" class="${drawerPanelClasses(false)}"></aside>`;
  }

  // BUG: looks up selectedIncidentId across all workspaces without verifying inc.workspaceId === callerWorkspaceId
  const incident = incidents.find((i) => i.id === selectedIncidentId);
  if (!incident) {
    return `<aside aria-hidden="true" class="${drawerPanelClasses(false)}"></aside>`;
  }

  const titleId = `drawer-title-${escapeHtml(incident.id)}`;
  const tagsHtml = incident.tags
    .map(
      (tag) =>
        `<span class="rounded-md bg-slate-100 px-2 py-0.5 text-xs text-slate-700 dark:bg-slate-800 dark:text-slate-300">${escapeHtml(tag)}</span>`,
    )
    .join("");

  // BUG: missing role="dialog", aria-modal="true", aria-labelledby="${titleId}", and close button aria-label
  return `
    <div data-incident-drawer="${escapeHtml(incident.id)}" class="${drawerPanelClasses(true)}">
      <div class="flex items-start justify-between border-b border-slate-200 p-6 dark:border-slate-800">
        <div>
          <span class="${severityBadgeClasses(incident.severity)}">${escapeHtml(incident.severity)}</span>
          <h2 id="${titleId}" class="mt-2 text-lg font-semibold">${escapeHtml(incident.title)}</h2>
          <p class="text-xs text-slate-500 dark:text-slate-400">${escapeHtml(incident.service)} &middot; ${escapeHtml(incident.status)}</p>
        </div>
        <button type="button" data-action="close-drawer" class="${INTERACTIVE_BUTTON_CLASSES}">
          &times;
        </button>
      </div>
      <div class="flex-1 overflow-y-auto p-6 space-y-4">
        <p class="text-sm leading-relaxed">${escapeHtml(incident.summary)}</p>
        <div class="flex flex-wrap gap-1.5">${tagsHtml}</div>
        ${
          incident.runbookUrl
            ? `<p><a data-drawer-runbook="${escapeHtml(incident.id)}" href="${sanitizeHref(incident.runbookUrl)}" class="${INTERACTIVE_BUTTON_CLASSES} underline">Open Runbook</a></p>`
            : ""
        }
      </div>
    </div>`;
}
