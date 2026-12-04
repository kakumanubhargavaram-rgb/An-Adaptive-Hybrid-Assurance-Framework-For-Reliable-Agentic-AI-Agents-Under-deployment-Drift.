"""Online experience: blend S_risk with outcomes of similar past faults."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

FAULT_KEYS = (
    "wrong_tool",
    "invalid_parameters",
    "empty_argument",
    "mutated_endpoint",
)

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "data" / "traces" / "experience.jsonl"
INTERVENTION_PATH = Path(__file__).resolve().parent.parent / "data" / "traces" / "interventions.jsonl"


class ExperienceMemory:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or DEFAULT_PATH
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def signature(self, features: dict[str, float]) -> str:
        bits = [str(int(bool(features.get(k)))) for k in FAULT_KEYS]
        return "".join(bits)

    def record(
        self,
        *,
        features: dict[str, float],
        action: str,
        success: bool,
        intent: str,
        pending_verify: bool = False,
        task_id: str | None = None,
        latency_ms: float | None = None,
        outcome_ok: bool | None = None,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        row = {
            "ts": now,
            "task_id": task_id,
            "signature": self.signature(features),
            "action": action,
            "success": bool(success),
            "intent": intent,
            "pending_verify": bool(pending_verify),
            "latency_ms": latency_ms,
            "outcome_ok": outcome_ok,
            "features": {k: float(features.get(k, 0) or 0) for k in FAULT_KEYS},
        }
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
        if action in {"AUTO_REPAIR", "HUMAN_VERIFY", "SAFE_STOP", "OFF"}:
            INTERVENTION_PATH.parent.mkdir(parents=True, exist_ok=True)
            with INTERVENTION_PATH.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")

    def similar(self, features: dict[str, float]) -> list[dict[str, Any]]:
        sig = self.signature(features)
        rows: list[dict[str, Any]] = []
        if not self.path.exists():
            return rows
        with self.path.open(encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if item.get("signature") == sig:
                    rows.append(item)
        return rows

    def blend_risk(self, model_risk: float, features: dict[str, float]) -> tuple[float, int, bool]:
        """Return (risk, similar_count, adapted). Needs 3 similar past rows to adapt."""
        past = self.similar(features)
        n = len(past)
        if n < 3:
            return round(float(model_risk), 4), n, False
        fails = sum(1 for p in past if not p.get("success") and not p.get("pending_verify"))
        empirical = fails / n
        blended = 0.7 * float(model_risk) + 0.3 * empirical
        return round(min(1.0, max(0.0, blended)), 4), n, True

    def intervention_evidence(self, action: str) -> dict[str, Any]:
        """Empirical success of an intervention from real logs. No invented rates."""
        rows: list[dict[str, Any]] = []
        path = INTERVENTION_PATH if INTERVENTION_PATH.exists() else self.path
        if path.exists():
            with path.open(encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        item = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if item.get("action") == action:
                        rows.append(item)
        n = len(rows)
        if n < 3:
            return {"action": action, "n": n, "status": "insufficient_evidence"}
        wins = sum(1 for r in rows if r.get("success") or r.get("pending_verify"))
        return {
            "action": action,
            "n": n,
            "status": "estimated",
            "success_rate": round(wins / n, 3),
        }
