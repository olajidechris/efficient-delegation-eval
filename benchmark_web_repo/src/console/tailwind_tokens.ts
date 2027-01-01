import type { Severity } from "./types.ts";

// BUG: non-responsive fixed 4-column grid breaks mobile viewports
export const KPI_GRID_CLASSES = "grid grid-cols-4 gap-4";

export const CARD_SURFACE_CLASSES =
  "rounded-xl border border-slate-200 bg-white p-4 text-slate-900 shadow-sm";

// BUG: outline-none without focus-visible:ring-2 breaks keyboard navigation visibility
export const INTERACTIVE_BUTTON_CLASSES =
  "inline-flex items-center justify-center gap-2 rounded-lg px-3 py-1.5 text-sm font-medium transition-colors outline-none";

export const TABLE_SCROLL_CONTAINER_CLASSES =
  "relative overflow-x-auto rounded-xl border border-slate-200 bg-white";

// BUG: missing sticky horizontal-viewport classes (e.g. sticky left-0) so wide tables push error banner off-screen
export const TABLE_ERROR_BANNER_WRAPPER_CLASSES =
  "w-full p-6 flex flex-col items-center justify-center gap-3 text-center";

export function severityBadgeClasses(severity: Severity): string {
  switch (severity) {
    case "critical":
      return "inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-semibold bg-red-100 text-red-800";
    case "high":
      return "inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-semibold bg-amber-100 text-amber-800";
    case "medium":
      return "inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-semibold bg-sky-100 text-sky-800";
    case "low":
      return "inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-semibold bg-slate-100 text-slate-700";
  }
}

export function drawerPanelClasses(isOpen: boolean): string {
  if (!isOpen) {
    return "hidden";
  }
  // BUG: includes both `hidden` and `flex` simultaneously + lacks `dark:` surface/text/border classes
  return "fixed inset-y-0 right-0 z-50 w-full max-w-lg border-l border-slate-200 bg-white text-slate-900 shadow-xl hidden flex flex-col";
}
