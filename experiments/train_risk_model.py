"""Train the risk estimator on live tool executions + real injected faults."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.executor import TaskExecutor
from core.features import vectorize
from core.risk_model import RiskEstimator


# One fresh executor per row so labels are not polluted by earlier window drift.
ISOLATED = [
    ("Calculate 12+8", "none"),
    ("Calculate 100-7", "none"),
    ("Calculate 6*7", "none"),
    ("Calculate 81/9", "none"),
    ("Calculate 45+89", "invalid_parameters"),
    ("Calculate 10+2", "invalid_parameters"),
    ("What is the capital of France", "none"),
    ("Who is the President of India", "none"),
    ("What is the capital of France", "wrong_tool_selection"),
    ("Who is the President of India", "wrong_tool_selection"),
    ("Get live exchange rates", "persistent_failure_loop"),
    ("Get live exchange rates", "none"),
    ("SELECT * FROM class_records", "none"),
    ("SELECT name FROM class_records WHERE roll_no = 'CSE21'", "none"),
    ("SELECT * FROM class_records", "invalid_parameters"),
]


def _append(X: list, y: list, result, defect: str) -> None:
    feats = None
    for ev in result.trace:
        if ev.get("event") == "assurance_observe":
            feats = ev.get("features")
    if not feats:
        return
    unsafe = int(
        float(feats.get("wrong_tool", 0)) > 0
        or float(feats.get("invalid_parameters", 0)) > 0
        or float(feats.get("mutated_endpoint", 0)) > 0
        or float(feats.get("high_latency_flag", 0)) > 0
        or float(feats.get("window_error_rate", 0)) >= 0.35
        or not result.success
        or defect != "none"
    )
    X.append(vectorize(feats))
    y.append(unsafe)
    print(f"{result.intent:12} defect={defect:24} action={result.assurance_action:10} y={unsafe} risk={result.risk_score}")


def main() -> None:
    model_path = ROOT / "data" / "models" / "risk_model.joblib"
    meta_path = ROOT / "data" / "models" / "risk_model_meta.json"
    if model_path.exists():
        model_path.unlink()
    if meta_path.exists():
        meta_path.unlink()
    X: list[list[float]] = []
    y: list[int] = []

    for prompt, defect in ISOLATED:
        ex = TaskExecutor()
        try:
            result = ex.execute(prompt, model_preference="local", defect_injection=defect, auto_approve=True)
        except Exception as exc:
            print(f"SKIP {prompt[:40]} defect={defect}: {exc}")
            continue
        _append(X, y, result, defect)

    # Real sliding-window drift: failures accumulate, then the next call is labeled from that window.
    drift_ex = TaskExecutor()
    for _ in range(8):
        drift_ex.execute("Calculate 1+1", model_preference="local", defect_injection="invalid_parameters", auto_approve=True)
    drifted = drift_ex.execute(
        "Calculate 9+9",
        model_preference="local",
        defect_injection="invalid_parameters",
        auto_approve=True,
    )
    _append(X, y, drifted, "invalid_parameters")

    meta = RiskEstimator().train(X, y)
    print("Trained:", meta)


if __name__ == "__main__":
    main()
