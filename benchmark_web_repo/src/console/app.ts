import { renderIncidentDrawerHtml } from "./components/drawer.ts";
import { renderIncidentTableHtml } from "./components/table.ts";
import { renderFilterToolbarHtml, renderKpiCardsHtml } from "./components/toolbar.ts";
import { selectVisibleIncidents } from "./filter_state.ts";
import type { ConsoleViewState, WorkspaceId } from "./types.ts";

export function renderConsoleHtml(state: ConsoleViewState, callerWorkspaceId: WorkspaceId): string {
  const pageResult = selectVisibleIncidents(state.incidents, state.filters, callerWorkspaceId);
  const kpisHtml = renderKpiCardsHtml(state.incidents, callerWorkspaceId);
  const toolbarHtml = renderFilterToolbarHtml(state.filters);
  const tableHtml = renderIncidentTableHtml({
    items: pageResult.items,
    filters: state.filters,
    selectedIds: state.selectedIds,
    isLoading: state.isLoading,
    isError: state.isError,
    isRetrying: state.isRetrying,
    errorMessage: state.errorMessage,
  });
  const drawerHtml = renderIncidentDrawerHtml(
    state.incidents,
    state.selectedIncidentId,
    callerWorkspaceId,
  );

  return `
    <div data-workspace="${callerWorkspaceId}" class="min-h-screen bg-slate-50 text-slate-900 dark:bg-slate-950 dark:text-slate-100">
      <header class="border-b border-slate-200 bg-white px-4 py-4 sm:px-6 lg:px-8 dark:border-slate-800 dark:bg-slate-900">
        <div class="mx-auto flex max-w-7xl items-center justify-between">
          <h1 class="text-xl font-bold tracking-tight">Incident &amp; Deployment Console</h1>
          <span class="text-xs font-mono text-slate-500 dark:text-slate-400">Page ${pageResult.page} of ${pageResult.totalPages}</span>
        </div>
      </header>
      <main class="mx-auto max-w-7xl space-y-6 px-4 py-6 sm:px-6 lg:px-8">
        ${kpisHtml}
        ${toolbarHtml}
        ${tableHtml}
      </main>
      ${drawerHtml}
    </div>`;
}
