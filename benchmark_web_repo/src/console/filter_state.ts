import type {
  FilterState,
  IncidentRecord,
  Severity,
  SortDirection,
  SortField,
  VisiblePageResult,
  WorkspaceId,
} from "./types.ts";

const SEVERITY_RANK: Record<Severity, number> = {
  critical: 4,
  high: 3,
  medium: 2,
  low: 1,
};

const VALID_SEVERITIES = new Set<Severity>(["critical", "high", "medium", "low"]);
const VALID_SORT_FIELDS = new Set<SortField>(["createdAt", "severity", "title"]);
const VALID_SORT_DIRS = new Set<SortDirection>(["asc", "desc"]);

export function defaultFilters(): FilterState {
  return {
    search: "",
    severities: [],
    status: "all",
    sortBy: "createdAt",
    sortDir: "desc",
    page: 1,
    pageSize: 10,
  };
}

export function selectVisibleIncidents(
  incidents: IncidentRecord[],
  filters: FilterState,
  callerWorkspaceId: WorkspaceId,
): VisiblePageResult {
  const q = filters.search.trim().toLowerCase();

  // BUG: when `q` is non-empty, callerWorkspaceId check is bypassed!
  let matched = incidents.filter((inc) => {
    if (!q && inc.workspaceId !== callerWorkspaceId) {
      return false;
    }
    if (filters.severities.length > 0 && !filters.severities.includes(inc.severity)) {
      return false;
    }
    if (filters.status !== "all" && inc.status !== filters.status) {
      return false;
    }
    if (q) {
      const hay = `${inc.title} ${inc.service} ${inc.summary} ${inc.tags.join(" ")}`.toLowerCase();
      if (!hay.includes(q)) {
        return false;
      }
    }
    return true;
  });

  matched = [...matched].sort((a, b) => {
    let cmp = 0;
    if (filters.sortBy === "severity") {
      cmp = SEVERITY_RANK[a.severity] - SEVERITY_RANK[b.severity];
    } else if (filters.sortBy === "title") {
      cmp = a.title.localeCompare(b.title);
    } else {
      cmp = a.createdAt - b.createdAt;
    }
    return filters.sortDir === "asc" ? cmp : -cmp;
  });

  const pageSize = Math.max(1, filters.pageSize || 10);
  const totalItems = matched.length;
  const totalPages = Math.max(1, Math.ceil(totalItems / pageSize));

  // BUG: does not clamp `filters.page` into [1, totalPages], returning empty rows when filters shrink results
  const page = filters.page;
  const start = (page - 1) * pageSize;
  const items = matched.slice(start, start + pageSize);

  return { items, totalItems, totalPages, page };
}

export function serializeFiltersToQuery(filters: FilterState): string {
  // BUG: raw string concatenation corrupts searches containing &, =, #, or +
  const parts: string[] = [];
  if (filters.search) {
    parts.push(`q=${filters.search}`);
  }
  if (filters.severities.length > 0) {
    parts.push(`sev=${filters.severities.join(",")}`);
  }
  if (filters.status !== "all") {
    parts.push(`status=${filters.status}`);
  }
  parts.push(`sort=${filters.sortBy}`);
  parts.push(`dir=${filters.sortDir}`);
  parts.push(`page=${filters.page}`);
  return parts.join("&");
}

export function parseFiltersFromQuery(queryString: string): FilterState {
  const base = defaultFilters();
  const params = new URLSearchParams(queryString.startsWith("?") ? queryString.slice(1) : queryString);
  const q = params.get("q");
  if (q !== null) {
    base.search = q;
  }
  const sevRaw = params.get("sev");
  if (sevRaw) {
    base.severities = sevRaw
      .split(",")
      .filter((s): s is Severity => VALID_SEVERITIES.has(s as Severity));
  }
  const status = params.get("status");
  if (status === "open" || status === "acknowledged" || status === "resolved" || status === "all") {
    base.status = status;
  }
  const sort = params.get("sort");
  if (sort && VALID_SORT_FIELDS.has(sort as SortField)) {
    base.sortBy = sort as SortField;
  }
  const dir = params.get("dir");
  if (dir && VALID_SORT_DIRS.has(dir as SortDirection)) {
    base.sortDir = dir as SortDirection;
  }
  const pageNum = Number.parseInt(params.get("page") ?? "1", 10);
  base.page = pageNum;
  return base;
}
