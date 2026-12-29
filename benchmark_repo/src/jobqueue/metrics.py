from __future__ import annotations

import threading
from collections import defaultdict


class MetricsCollector:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[tuple[str, str], int] = defaultdict(int)

    def increment(self, metric: str, tenant_id: str = "_global", amount: int = 1) -> None:
        with self._lock:
            self._counters[(metric, tenant_id)] += amount

    def get(self, metric: str, tenant_id: str = "_global") -> int:
        with self._lock:
            return self._counters.get((metric, tenant_id), 0)

    def snapshot(self) -> dict[str, dict[str, int]]:
        with self._lock:
            result: dict[str, dict[str, int]] = {}
            for (metric, tenant_id), value in sorted(self._counters.items()):
                result.setdefault(metric, {})[tenant_id] = value
            return result
