"""Turn a class-register sentence into SQL. Used on first turns and picture OCR."""

from __future__ import annotations

import json
import re
from typing import Any

from core.tools import CLASS_DB


def _rows() -> list[dict[str, Any]]:
    if not CLASS_DB.exists():
        return []
    try:
        data = json.loads(CLASS_DB.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return []
    return data if isinstance(data, list) else []


def nl_to_register_sql(text: str) -> str | None:
    raw = (text or "").strip()
    if not raw:
        return None
    lower = raw.lower()
    if re.match(r"^(select|insert|update|delete)\s+", lower):
        return None
    if re.search(r"\b(list|show|display|print)\b.*\b(class|register|students|records)\b", lower) or re.match(
        r"^(list class|show class|class list|list the class)\b", lower
    ):
        return "SELECT * FROM class_records"

    rows = _rows()
    grade_m = re.search(
        r"(?:grade\s*(?:to|=)|to\s+grade|(?:change|set|make|update|mark).{0,60}?\bto)\s*['\"]?([A-Fa-f][+-]?)['\"]?",
        raw,
        flags=re.I,
    )
    if not grade_m:
        grade_m = re.search(r"\bgrade\s+['\"]?([A-Fa-f][+-]?)['\"]?", raw, flags=re.I)

    roll = None
    mroll = re.search(r"\b(CSE\d+)\b", raw, flags=re.I)
    if mroll:
        roll = mroll.group(1).upper()
    if not roll:
        for r in rows:
            name = str(r.get("name") or "")
            if not name:
                continue
            if name.lower() in lower:
                roll = str(r.get("roll_no"))
                break
            first = name.split()[0]
            if len(first) >= 3 and re.search(rf"\b{re.escape(first)}\b", raw, flags=re.I):
                roll = str(r.get("roll_no"))
                break
    if not roll and rows and re.search(r"lowest attendance|lowest att\b|least attendance", lower):
        roll = str(min(rows, key=lambda r: int(r.get("attendance") or 0)).get("roll_no"))

    if roll and grade_m and re.search(r"\b(change|update|set|make|mark|grade)\b", lower):
        grade = grade_m.group(1).upper()
        return f"UPDATE class_records SET grade = '{grade}' WHERE roll_no = '{roll}'"
    return None
