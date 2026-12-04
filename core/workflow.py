"""Split a two-step class-register prompt into read then write."""

from __future__ import annotations

import re

from core.intent import _extract_sql, _is_sql
from core.tools import is_mutating_sql


def split_sql_workflow(prompt: str) -> list[str] | None:
    text = (prompt or "").strip()
    if not text:
        return None
    parts = re.split(r"\bthen\b", text, maxsplit=1, flags=re.IGNORECASE)
    stmts = re.findall(
        r"((?:select|insert|update|delete)\s+.+?)(?:;|$)",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    stmts = [s.strip() for s in stmts if s.strip()]
    if len(parts) == 2:
        left, right = parts[0].strip(), parts[1].strip()
        read = _extract_sql(left) if _is_sql(left.lower()) else ""
        if not read and re.search(r"\b(list|show|read)\b.*\bclass\b", left.lower()):
            read = "SELECT * FROM class_records"
        write = _extract_sql(right) or right
        if read and write and read.lower() != write.lower():
            return [read, write]
    if len(stmts) >= 2:
        return stmts[:2]
    return None


def workflow_write_is_mutating(steps: list[str]) -> bool:
    return bool(steps) and is_mutating_sql(steps[-1])
