"""Classify user prompts into executable intents."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from core.register_nl import nl_to_register_sql

IntentType = Literal["math", "code", "knowledge", "exchange_rate", "sql", "weather", "general"]


@dataclass
class Intent:
    type: IntentType
    language: str | None = None
    expression: str | None = None
    topic: str | None = None
    query: str | None = None
    place: str | None = None


def classify_prompt(prompt: str) -> Intent:
    text = prompt.strip()
    lower = text.lower()

    if _is_math(lower):
        return Intent(type="math", expression=_extract_math_expression(text))

    if _is_exchange_rate(lower):
        return Intent(type="exchange_rate")

    if _is_weather(lower):
        return Intent(type="weather", place=_extract_place(text))

    register_sql = nl_to_register_sql(text)
    if register_sql:
        return Intent(type="sql", query=register_sql)

    if _is_sql(lower):
        return Intent(type="sql", query=_extract_sql(text) or register_sql)

    if _is_code(lower):
        return Intent(type="code", language=_detect_language(lower))

    if _is_practical_question(lower):
        return Intent(type="general")

    if _is_knowledge(lower):
        return Intent(type="knowledge", topic=_extract_topic(text))

    return Intent(type="general")


def _glue_ocr_math(text: str) -> str:
    """Join digits that OCR split with spaces/commas: '5 6 7 5675 + 4 563789'."""
    t = re.sub(r"(?<=\d)[\s,](?=\d)", "", text)
    t = re.sub(r"\s*([+\-*/^])\s*", r"\1", t)
    return t


def _is_math(lower: str) -> bool:
    glued = _glue_ocr_math(lower)
    mixed = bool(
        re.search(
            r"\b(weather|temperature|forecast|tuition|cost of|fees?|who is|update |select )\b",
            lower,
        )
    )
    has_expr = bool(re.search(r"\d+[+\-*/^]\d+", glued))
    if mixed and not re.match(r"^(calculate|compute)\b", lower):
        return False
    if has_expr:
        return True
    return bool(re.match(r"^(calculate|compute)\b", lower)) and has_expr


def _extract_math_expression(text: str) -> str:
    glued = _glue_ocr_math(text)
    matches = re.findall(r"\d+(?:\.\d+)?(?:[+\-*/^]\d+(?:\.\d+)?)+", glued)
    if matches:
        return max(matches, key=lambda s: (s.count("+") + s.count("-") + s.count("*") + s.count("/") + len(s), len(s)))
    return glued


def _is_exchange_rate(lower: str) -> bool:
    return any(k in lower for k in ("exchange rate", "fx rate", "currency rate", "live rate", "forex"))


def _is_sql(lower: str) -> bool:
    return any(
        k in lower
        for k in (
            "select ",
            "insert ",
            "update ",
            "delete ",
            "sql",
            "database",
            "class_records",
            "class records",
            "attendance",
            "roll_no",
            "query records",
            "query database",
            "class register",
        )
    ) or bool(re.search(r"\b(list class|show class|class list)\b", lower))


def _extract_sql(text: str) -> str:
    match = re.search(
        r"((?:select|insert|update|delete)\s+.+?)(?:;|$)",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    return match.group(1).strip() if match else ""


def _is_code(lower: str) -> bool:
    keys = (
        "code",
        "program",
        "script",
        "python",
        "java",
        "javascript",
        "c++",
        "cpp",
        "fibonacci",
        "prime number",
        "prime numbers",
    )
    return any(k in lower for k in keys) or ("prime" in lower and "minister" not in lower)


def _detect_language(lower: str) -> str:
    if "java" in lower and "javascript" not in lower:
        return "java"
    if "python" in lower:
        return "python"
    if "javascript" in lower or " node" in lower:
        return "javascript"
    if "c++" in lower or "cpp" in lower:
        return "cpp"
    return "python"


def _is_weather(lower: str) -> bool:
    return any(
        k in lower
        for k in (
            "weather",
            "temperature",
            "forecast",
            "how hot",
            "how cold",
            "humidity",
            "degrees c",
            "°c",
        )
    )


def _extract_place(text: str) -> str:
    match = re.search(r"\b(?:in|at|for)\s+([A-Za-z][A-Za-z\s.'-]+)\s*$", text.strip(" ?."))
    if match:
        return match.group(1).strip()
    cleaned = re.sub(
        r"^(what is|what's|tell me|how's|how is)\s+(the\s+)?",
        "",
        text.strip(),
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"\b(weather|temperature|forecast|humidity|right now|today|currently)\b",
        " ",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ?.")
    return cleaned or text.strip()


def _is_knowledge(lower: str) -> bool:
    return any(
        lower.startswith(p)
        for p in (
            "who is",
            "what is",
            "what's",
            "tell me about",
            "where is",
            "explain",
            "information about",
        )
    ) or any(k in lower for k in ("president of", "capital of", "history of"))


def _extract_topic(text: str) -> str:
    cleaned = re.sub(
        r"^(who is|what is|what's|tell me about|where is|explain|information about)\s+",
        "",
        text.strip(),
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"^the\s+", "", cleaned.strip(), flags=re.IGNORECASE)
    return cleaned.strip(" ?.")


def _is_practical_question(lower: str) -> bool:
    """Current costs, visas, 'for an Indian student' — Wikipedia is the wrong tool."""
    return bool(
        re.search(
            r"\b(cost|tuition|fees?|how much|living (cost|expenses)|visa|"
            r"for (an? )?indian students?|for (an? )?international students?|"
            r"studying masters? in)\b",
            lower,
        )
    )
