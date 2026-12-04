"""Live reliability twin: real counts only, no invented scores."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

TWIN_PATH = Path(__file__).resolve().parent.parent / "data" / "models" / "reliability_twin.json"


class ReliabilityTwin:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or TWIN_PATH
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.tools: dict[str, dict[str, int]] = {}
        self.recoveries: dict[str, dict[str, int]] = {}
        self.n = 0
        self.successes = 0
        self.load()

    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return
        self.n = int(data.get("n") or 0)
        self.successes = int(data.get("successes") or 0)
        self.tools = self._as_counts(data.get("tool_reputation"))
        self.recoveries = self._as_counts(data.get("recovery"))

    @staticmethod
    def _as_counts(raw: Any) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {}
        if not isinstance(raw, dict):
            return out
        for name, row in raw.items():
            if not isinstance(row, dict):
                continue
            out[str(name)] = {
                "ok": int(row.get("ok") or 0),
                "fail": int(row.get("fail") or 0),
            }
        return out

    def record_tool(self, tool: str, ok: bool) -> None:
        if not tool:
            return
        row = self.tools.setdefault(tool, {"ok": 0, "fail": 0})
        key = "ok" if ok else "fail"
        row[key] = int(row.get(key) or 0) + 1

    def record_recovery(self, action: str, ok: bool) -> None:
        if action not in {"AUTO_REPAIR", "HUMAN_VERIFY", "SAFE_STOP", "OFF"}:
            return
        row = self.recoveries.setdefault(action, {"ok": 0, "fail": 0})
        key = "ok" if ok else "fail"
        row[key] = int(row.get(key) or 0) + 1

    def snapshot(self, *, drift: dict[str, Any], budget_left: int) -> dict[str, Any]:
        tools = {}
        for name, counts in self.tools.items():
            tot = counts.get("ok", 0) + counts.get("fail", 0)
            tools[name] = {
                "n": tot,
                "ok": counts.get("ok", 0),
                "fail": counts.get("fail", 0),
                "status": "insufficient_evidence" if tot < 3 else "estimated",
                "success_rate": None if tot < 3 else round(int(counts.get("ok") or 0) / tot, 3),
            }
        rec = {}
        for name, counts in self.recoveries.items():
            tot = counts.get("ok", 0) + counts.get("fail", 0)
            rec[name] = {
                "n": tot,
                "ok": counts.get("ok", 0),
                "fail": counts.get("fail", 0),
                "status": "insufficient_evidence" if tot < 3 else "estimated",
                "success_rate": None if tot < 3 else round(int(counts.get("ok") or 0) / tot, 3),
            }
        body = {
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "n": self.n,
            "successes": self.successes,
            "task_success_rate": None if self.n < 3 else round(self.successes / self.n, 3),
            "success_rate_status": "insufficient_evidence" if self.n < 3 else "estimated",
            "drift": drift,
            "repair_budget_left": budget_left,
            "tool_reputation": tools,
            "recovery": rec,
        }
        self.path.write_text(json.dumps(body, indent=2), encoding="utf-8")
        return body

    def observe_task(self, *, success: bool, tool: str | None, action: str, pending: bool) -> None:
        self.n += 1
        if success or pending:
            self.successes += 1
        if tool:
            self.record_tool(tool, success or pending)
        self.record_recovery(action, success or pending)
