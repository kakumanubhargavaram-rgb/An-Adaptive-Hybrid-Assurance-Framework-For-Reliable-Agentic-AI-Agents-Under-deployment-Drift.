"""Labels shown in the operator UI — no vendor model names."""

from __future__ import annotations

_TOOLS = {
    "calculator": "calculator",
    "wikipedia": "wikipedia",
    "open-meteo": "weather",
    "weather_api": "weather",
    "open.er-api.com": "exchange rates",
    "class_records.json": "class register",
    "sql": "class register",
}


def public_model_label(model: str | None, *, is_local: bool = False, provider: str = "") -> str:
    raw = (model or "").strip()
    key = raw.lower()
    if key in _TOOLS:
        return _TOOLS[key]
    if provider == "tool" or key in {"calculator", "wikipedia"}:
        return _TOOLS.get(key, raw or "tool")
    if provider in {"ollama", "local"} or is_local:
        return "local model"
    return "cloud model"
