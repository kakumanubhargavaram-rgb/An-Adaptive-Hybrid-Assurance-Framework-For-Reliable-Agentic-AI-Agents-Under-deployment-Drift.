"""Policy mapping from estimated risk to guardrail actions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from core.risk_model import RiskEstimator

GuardrailAction = Literal["ALLOW", "AUTO_REPAIR", "HUMAN_VERIFY", "SAFE_STOP", "OFF", "VERIFY", "RESTRICT", "REPLAN"]


@dataclass
class GuardrailDecision:
    action: GuardrailAction
    risk_score: float
    reliability_score: float
    reason: str
    estimator: str
    features: dict[str, float]


class AssuranceGuard:
    def __init__(self, estimator: RiskEstimator | None = None) -> None:
        self.estimator = estimator or RiskEstimator()

    def score(self, features: dict[str, float]) -> tuple[float, float, str]:
        risk = self.estimator.predict_risk(features)
        reliability = max(0.0, 1.0 - risk)
        return round(risk, 4), round(reliability, 4), self.estimator.source

    def decide(self, features: dict[str, float], action: str, reason: str) -> GuardrailDecision:
        risk, reliability, source = self.score(features)
        return GuardrailDecision(
            action=action,  # type: ignore[arg-type]
            risk_score=risk,
            reliability_score=reliability,
            reason=reason,
            estimator=source,
            features=features,
        )
