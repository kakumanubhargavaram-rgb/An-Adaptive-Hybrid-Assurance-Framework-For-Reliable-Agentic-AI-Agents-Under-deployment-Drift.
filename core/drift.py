"""Sliding-window deployment-drift monitor over real execution outcomes."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Deque

from core.config import SETTINGS


@dataclass
class DriftSnapshot:
    window_size: int
    error_count: int
    error_rate: float
    mean_latency_ms: float
    drifted: bool
    reason: str


class DriftMonitor:
    """Tracks recent successes, failures, and latencies from live runs."""

    def __init__(self, window: int | None = None) -> None:
        self.window = window or SETTINGS.drift_window
        self._events: Deque[dict] = deque(maxlen=self.window)

    def record(self, success: bool, latency_ms: float, tool_error: bool = False) -> None:
        self._events.append(
            {
                "success": success,
                "latency_ms": float(latency_ms),
                "tool_error": tool_error,
            }
        )

    def snapshot(self) -> DriftSnapshot:
        n = len(self._events)
        if n == 0:
            return DriftSnapshot(0, 0, 0.0, 0.0, False, "insufficient_history")

        errors = sum(1 for e in self._events if (not e["success"]) or e["tool_error"])
        error_rate = errors / n
        mean_lat = sum(e["latency_ms"] for e in self._events) / n
        drifted = error_rate >= SETTINGS.drift_error_rate
        reason = (
            f"error_rate={error_rate:.2f} >= {SETTINGS.drift_error_rate}"
            if drifted
            else "within_bounds"
        )
        return DriftSnapshot(n, errors, round(error_rate, 4), round(mean_lat, 2), drifted, reason)
