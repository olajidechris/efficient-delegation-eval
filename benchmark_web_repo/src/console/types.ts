export type WorkspaceId = string;

export type Severity = "critical" | "high" | "medium" | "low";

export type IncidentStatus = "open" | "acknowledged" | "resolved";

export type SortField = "createdAt" | "severity" | "title";

export type SortDirection = "asc" | "desc";

export interface IncidentRecord {
  id: string;
  workspaceId: WorkspaceId;
  title: string;
  service: string;
  severity: Severity;
  status: IncidentStatus;
  createdAt: number;
  summary: string;
  runbookUrl?: string;
  tags: string[];
}

export interface FilterState {
  search: string;
  severities: Severity[];
  status: IncidentStatus | "all";
  sortBy: SortField;
  sortDir: SortDirection;
  page: number;
  pageSize: number;
}

export interface VisiblePageResult {
  items: IncidentRecord[];
  totalItems: number;
  totalPages: number;
  page: number;
}

export interface ConsoleViewState {
  incidents: IncidentRecord[];
  filters: FilterState;
  selectedIncidentId: string | null;
  selectedIds?: string[];
  isLoading?: boolean;
  isError?: boolean;
  isRetrying?: boolean;
  errorMessage?: string;
}
