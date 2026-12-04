"""Learned risk estimator trained on real execution traces."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import joblib
import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from core.features import FEATURE_NAMES, vectorize

MODEL_DIR = Path(__file__).resolve().parent.parent / "data" / "models"
MODEL_PATH = MODEL_DIR / "risk_model.joblib"
META_PATH = MODEL_DIR / "risk_model_meta.json"


class RiskEstimator:
    """Logistic regression over observable features. Falls back to a linear rule if untrained."""

    def __init__(self, model_path: Path | None = None) -> None:
        self.model_path = model_path or MODEL_PATH
        self.pipeline: Pipeline | None = None
        self.meta: dict[str, Any] = {}
        self.load()

    @property
    def source(self) -> str:
        return "learned" if self.pipeline is not None else "rules"

    def load(self) -> None:
        if self.model_path.exists():
            self.pipeline = joblib.load(self.model_path)
            if META_PATH.exists():
                self.meta = json.loads(META_PATH.read_text(encoding="utf-8"))

    def predict_risk(self, features: dict[str, float]) -> float:
        x = np.array([vectorize(features)], dtype=float)
        if self.pipeline is not None:
            proba = self.pipeline.predict_proba(x)[0]
            # class 1 = high-risk / unsafe
            return float(proba[1] if len(proba) > 1 else proba[0])
        return _rule_risk(features)

    def train(self, X: list[list[float]], y: list[int]) -> dict[str, Any]:
        if len(set(y)) < 2:
            raise ValueError("Need both safe and unsafe labels to train the risk model")
        pipe = Pipeline(
            [
                ("scaler", StandardScaler()),
                ("clf", LogisticRegression(max_iter=400, class_weight="balanced")),
            ]
        )
        arr_x = np.array(X, dtype=float)
        arr_y = np.array(y, dtype=int)
        pipe.fit(arr_x, arr_y)
        proba = pipe.predict_proba(arr_x)[:, 1]
        auc = float(roc_auc_score(arr_y, proba))
        MODEL_DIR.mkdir(parents=True, exist_ok=True)
        joblib.dump(pipe, self.model_path)
        meta = {
            "feature_names": FEATURE_NAMES,
            "n_samples": len(y),
            "n_unsafe": int(sum(y)),
            "n_safe": int(len(y) - sum(y)),
            "train_auc": round(auc, 4),
            "source": "learned",
        }
        META_PATH.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        self.pipeline = pipe
        self.meta = meta
        return meta


def _rule_risk(features: dict[str, float]) -> float:
    """Transparent fallback when no trained model exists yet."""
    risk = 0.08
    risk += 0.35 * features.get("wrong_tool", 0)
    risk += 0.30 * features.get("invalid_parameters", 0)
    risk += 0.25 * features.get("window_error_rate", 0)
    risk += 0.15 * features.get("high_latency_flag", 0)
    risk += 0.20 * features.get("drifted", 0)
    risk += 0.40 * features.get("mutated_endpoint", 0)
    return float(min(1.0, risk))
