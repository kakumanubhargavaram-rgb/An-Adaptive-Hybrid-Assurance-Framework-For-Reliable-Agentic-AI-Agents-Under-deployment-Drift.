"""Drift window from real injected faults on the live executor.

  .\\.venv\\Scripts\\python.exe experiments\\eval_drift_window.py
"""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.executor import TaskExecutor

OUT = ROOT / "data" / "metrics"
OUT.mkdir(parents=True, exist_ok=True)


def main() -> None:
    ex = TaskExecutor()
    rows: list[dict] = []
    for i in range(3):
        r = ex.execute("Calculate 67+11", model_preference="local", defect_injection="none")
        snap = ex.drift.snapshot()
        rows.append(
            {
                "step": i,
                "phase": "healthy",
                "success": int(r.success),
                "error_rate": snap.error_rate,
                "window_size": snap.window_size,
                "drifted": int(snap.drifted),
                "reason": snap.reason,
            }
        )
    for i in range(6):
        r = ex.execute(
            "Calculate 67+11",
            model_preference="local",
            defect_injection="invalid_parameters",
            assurance_enabled=False,
        )
        snap = ex.drift.snapshot()
        rows.append(
            {
                "step": 3 + i,
                "phase": "injected_empty_params_controller_off",
                "success": int(r.success),
                "error_rate": snap.error_rate,
                "window_size": snap.window_size,
                "drifted": int(snap.drifted),
                "reason": snap.reason,
            }
        )
    _csv = OUT / "drift_window_runs.csv"
    with _csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    (OUT / "drift_window.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")
    print(json.dumps(rows, indent=2))
    print(f"wrote {_csv}")


if __name__ == "__main__":
    main()
