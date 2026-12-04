"""Check whether a tool result actually satisfies the classified intent."""

from __future__ import annotations

from core.features import expected_tool_for
from core.intent import Intent
from core.tools import safe_calculate


def outcome_matches(intent: Intent, tool: str, answer: str, *, success: bool, preference: str = "auto") -> tuple[bool, str]:
    if not success:
        return False, "tool call failed"
    text = (answer or "").strip()
    if not text:
        return False, "empty tool result"
    expected = expected_tool_for(intent, preference)

    if intent.type == "math":
        if tool != "calculator":
            return False, f"math needs calculator, ran `{tool}`"
        try:
            expected_value = safe_calculate(intent.expression or "")
        except Exception:
            expected_value = None
        if expected_value and expected_value not in text:
            return False, f"calculator output did not contain {expected_value}"
        return True, "numeric result matches the expression"

    if intent.type == "sql":
        if tool != "sql":
            return False, f"sql needs sql, ran `{tool}`"
        if "class records" in text.lower() or "roll_no" in text.lower() or "|" in text:
            return True, "sql result looks like the class register"
        return False, "sql result did not look like register rows"

    if intent.type == "exchange_rate":
        if "INR" not in text and "USD" not in text:
            return False, "FX result missing currency rates"
        return True, "FX result contains live rates"

    if intent.type == "weather":
        if tool != "weather_api":
            return False, f"weather needs weather_api, ran `{tool}`"
        low = text.lower()
        if "°" in text or "celsius" in low or "temperature" in low:
            return True, "weather result contains a temperature"
        return False, "weather result missing temperature"

    if intent.type == "knowledge":
        if expected == "llm":
            if len(text) < 40:
                return False, "knowledge result too short"
            return True, "cloud/local LLM answered the knowledge question"
        if tool != "wikipedia" and expected == "wikipedia":
            return False, f"knowledge needs wikipedia, ran `{tool}`"
        if len(text) < 40:
            return False, "knowledge result too short"
        return True, "knowledge result has retrieved text"

    return True, "no strict outcome check for this intent"
