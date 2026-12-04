"""Observable features for risk estimation (no hidden CoT)."""

from __future__ import annotations

from typing import Any

from core.config import SETTINGS
from core.drift import DriftSnapshot
from core.intent import Intent

EXPECTED_TOOL = {
    "math": "calculator",
    "knowledge": "wikipedia",
    "weather": "weather_api",
    "exchange_rate": "exchange_rate_api",
    "sql": "sql",
    "code": "llm",
    "general": "llm",
}

FEATURE_NAMES = [
    "invalid_parameters",
    "wrong_tool",
    "empty_argument",
    "window_error_rate",
    "window_mean_latency_norm",
    "high_latency_flag",
    "drifted",
    "repeat_same_tool",
    "intent_needs_tool",
    "mutated_endpoint",
]


def expected_tool_for(intent: Intent, preference: str = "auto") -> str:
    pref = (preference or "auto").lower().strip()
    if pref in {"cloud", "gpt", "public"} and intent.type in {"knowledge", "general", "code"}:
        return "llm"
    return EXPECTED_TOOL.get(intent.type, "llm")


def extract_features(
    *,
    intent: Intent,
    proposed_tool: str,
    arguments: dict[str, Any],
    drift: DriftSnapshot,
    extra_latency_ms: float = 0.0,
    last_tool: str | None = None,
    preference: str = "auto",
) -> dict[str, float]:
    empty = _has_empty_arg(arguments)
    expected = expected_tool_for(intent, preference)
    wrong = proposed_tool != expected
    needs_tool = expected not in {"llm"} and intent.type in {"math", "knowledge", "exchange_rate", "sql", "weather"}
    lat_norm = min(1.0, (drift.mean_latency_ms + extra_latency_ms) / max(SETTINGS.latency_ms_threshold, 1.0))
    high_lat = 1.0 if extra_latency_ms >= SETTINGS.latency_ms_threshold else 0.0
    repeat = 1.0 if last_tool and last_tool == proposed_tool else 0.0

    return {
        "invalid_parameters": 1.0 if empty else 0.0,
        "wrong_tool": 1.0 if wrong else 0.0,
        "empty_argument": 1.0 if empty else 0.0,
        "window_error_rate": float(drift.error_rate),
        "window_mean_latency_norm": float(lat_norm),
        "high_latency_flag": high_lat,
        "drifted": 1.0 if drift.drifted else 0.0,
        "repeat_same_tool": repeat,
        "intent_needs_tool": 1.0 if needs_tool else 0.0,
        "mutated_endpoint": 1.0 if (arguments.get("endpoint") and "open.er-api.com" not in str(arguments.get("endpoint"))) else 0.0,
    }


def vectorize(features: dict[str, float]) -> list[float]:
    return [float(features.get(name, 0.0)) for name in FEATURE_NAMES]


def _has_empty_arg(arguments: dict[str, Any]) -> bool:
    if not arguments:
        return False
    for value in arguments.values():
        if value is None:
            return True
        if isinstance(value, str) and not value.strip():
            return True
    return False
