"""One operator chat session. Follow-ups are rewritten locally — never dump the register to a cloud model."""

from __future__ import annotations

import json
import re
import threading
import uuid
from pathlib import Path
from typing import Any

from core.intent import classify_prompt, _detect_language
from core.tools import CLASS_DB

SESSION_PATH = Path(__file__).resolve().parent.parent / "data" / "sessions" / "current.json"


def _students() -> list[dict[str, Any]]:
    if not CLASS_DB.exists():
        return []
    try:
        rows = json.loads(CLASS_DB.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return []
    return rows if isinstance(rows, list) else []


def _num_from_answer(answer: str) -> str | None:
    m = re.search(r"The result is \*\*([-\d.]+)\*\*", answer or "")
    if m:
        return m.group(1)
    m = re.search(r"\*\*([-\d.]+)\*\*", answer or "")
    return m.group(1) if m else None


def context_from_turn(*, resolved: str, result: Any) -> dict[str, Any]:
    intent = classify_prompt(resolved)
    query = intent.query or ""
    roll = None
    m = re.search(r"roll_no\s*=\s*'([^']+)'", query, flags=re.I)
    if m:
        roll = m.group(1)
    diffs = (getattr(result, "write_preview", None) or {}).get("diffs") or []
    if not roll and diffs:
        roll = diffs[0].get("roll_no")
    name = None
    if roll:
        for row in _students():
            if str(row.get("roll_no")) == str(roll):
                name = row.get("name")
                break
    code_topic = None
    if intent.type == "code":
        code_topic = re.sub(
            r"^(python|java|javascript|c\+\+|cpp)?\s*code\s+(for\s+)?",
            "",
            resolved,
            flags=re.I,
        ).strip(" .")
    return {
        "intent": intent.type,
        "place": intent.place,
        "expression": intent.expression,
        "topic": intent.topic,
        "query": query or None,
        "roll_no": roll,
        "name": name,
        "language": intent.language,
        "code_topic": code_topic or None,
        "last_number": _num_from_answer(getattr(result, "answer", "") or ""),
        "students": [
            {
                "roll_no": r.get("roll_no"),
                "name": r.get("name"),
                "attendance": r.get("attendance"),
                "grade": r.get("grade"),
            }
            for r in _students()
        ],
    }


def resolve_followup(text: str, ctx: dict[str, Any] | None) -> tuple[str, bool, str]:
    raw = (text or "").strip()
    if not raw:
        return raw, False, "empty"
    classified = classify_prompt(raw)
    if classified.type == "sql" and classified.query:
        q = classified.query.strip()
        if q.lower() != raw.strip().rstrip(";").lower():
            return q, True, "nl_register"
        return raw, False, "explicit"
    if not ctx:
        return raw, False, "first_turn"
    if _is_complete(classified, raw):
        return raw, False, "explicit"

    last_intent = ctx.get("intent")

    for fn in (
        _rewrite_undo,
        _rewrite_replay,
        _rewrite_deixis,
        _rewrite_cross_tool,
        _rewrite_weather,
        _rewrite_sql,
        _rewrite_math,
        _rewrite_knowledge,
        _rewrite_code,
    ):
        hit = fn(raw, ctx, last_intent)
        if hit:
            return hit
    return raw, False, "no_rewrite"


def _deixis_roll(raw: str, ctx: dict[str, Any] | None) -> str | None:
    rows = _students()
    if not rows:
        return None
    lower = raw.lower()
    if re.search(r"lowest attendance|lowest att\b|least attendance", lower):
        return min(rows, key=lambda r: int(r.get("attendance") or 0)).get("roll_no")
    if re.search(r"highest attendance|highest att\b|most attendance", lower):
        return max(rows, key=lambda r: int(r.get("attendance") or 0)).get("roll_no")
    gm = re.search(r"\bthe\s+([A-Fa-f][+-]?)\s+student\b", lower)
    if gm:
        want = gm.group(1).upper()
        for r in rows:
            if str(r.get("grade") or "").upper() == want:
                return r.get("roll_no")
    if re.search(r"\b(her|him|that student|the same student|again)\b", lower) and ctx:
        return ctx.get("roll_no")
    return None


def _rewrite_deixis(raw: str, ctx: dict[str, Any], last_intent: str | None) -> tuple[str, bool, str] | None:
    lower = raw.lower()
    roll = _deixis_roll(raw, ctx)
    grade_m = re.search(r"(?:grade\s*(?:to|=)|to\s+grade|to)\s*['\"]?([A-Fa-f][+-]?)['\"]?", raw)
    if roll and grade_m:
        grade = grade_m.group(1).upper()
        return (
            f"UPDATE class_records SET grade = '{grade}' WHERE roll_no = '{roll}'",
            True,
            "followup_deixis_write",
        )
    if roll and re.search(r"who|which|lowest|highest|the [a-f] student", lower) and not grade_m:
        return "SELECT * FROM class_records", True, "followup_deixis_read"
    return None


def _rewrite_cross_tool(raw: str, ctx: dict[str, Any], last_intent: str | None) -> tuple[str, bool, str] | None:
    lower = raw.lower()
    if last_intent == "weather" and re.search(r"\b(exchange|rupee|dollar|fx|forex|currency)\b", lower):
        return "Get live exchange rates", True, "followup_cross_fx"
    if last_intent == "knowledge" and re.search(r"\b(class list|class register|in the class|class records)\b", lower):
        return "SELECT * FROM class_records", True, "followup_cross_sql"
    return None


def _rewrite_undo(raw: str, ctx: dict[str, Any], last_intent: str | None) -> tuple[str, bool, str] | None:
    if not re.match(r"^\s*(undo that|undo|revert that|put it back)\s*$", raw, flags=re.I):
        return None
    lw = (ctx or {}).get("last_write") or {}
    roll = lw.get("roll_no")
    before = lw.get("before_grade")
    if not roll or before is None:
        return None
    return (
        f"UPDATE class_records SET grade = '{before}' WHERE roll_no = '{roll}'",
        True,
        "followup_undo",
    )


def _rewrite_replay(raw: str, ctx: dict[str, Any], last_intent: str | None) -> tuple[str, bool, str] | None:
    m = re.match(r"^\s*do that again(?:\s+for)?\s+([A-Za-z0-9]+)\s*$", raw, flags=re.I)
    if not m:
        return None
    last_q = (ctx or {}).get("query") or ""
    if not last_q.lower().startswith("update"):
        return None
    target = m.group(1)
    rows = _students()
    roll = target
    for r in rows:
        if str(r.get("roll_no") or "").lower() == target.lower():
            roll = r.get("roll_no")
            break
        if str(r.get("name") or "").split()[0].lower() == target.lower():
            roll = r.get("roll_no")
            break
    q = re.sub(r"roll_no\s*=\s*'[^']+'", f"roll_no = '{roll}'", last_q, flags=re.I)
    if q == last_q:
        gm = re.search(r"grade\s*=\s*'([^']+)'", last_q, flags=re.I)
        grade = gm.group(1) if gm else "C"
        q = f"UPDATE class_records SET grade = '{grade}' WHERE roll_no = '{roll}'"
    return q, True, "followup_replay_other"


def _is_complete(intent, raw: str) -> bool:
    if intent.type == "sql" and intent.query:
        return True
    if intent.type == "exchange_rate":
        return True
    if intent.type == "math" and intent.expression and re.search(r"\d+\s*[\+\-\*/^]", intent.expression):
        return True
    if intent.type == "weather" and intent.place:
        token = intent.place.strip().lower()
        if token not in {"there", "here", "same", "that", "it"} and len(token) > 1:
            return True
    if intent.type == "knowledge" and intent.topic and len(intent.topic.split()) >= 2:
        if not re.match(r"^(more|and then|what else|tell me more)\b", raw.strip(), flags=re.I):
            return True
    if intent.type == "code" and len(raw) > 24 and not re.match(r"^(now|same|that)\b", raw.strip(), flags=re.I):
        return True
    return False


def _rewrite_weather(raw: str, ctx: dict[str, Any], last_intent: str | None) -> tuple[str, bool, str] | None:
    m = re.match(
        r"^\s*(?:and|also|what about|how about|now(?:\s+in)?|in)\s+([A-Za-z][A-Za-z\s.'-]{1,40})\??\s*$",
        raw,
        flags=re.I,
    )
    if m and (last_intent == "weather" or ctx.get("place")):
        place = m.group(1).strip(" ?.")
        if place.lower() not in {"there", "here", "same", "that", "it", "grade", "class"}:
            return f"what is the temperature in {place}", True, "followup_weather_place"
    if last_intent == "weather" and ctx.get("place"):
        if re.match(r"^\s*(and there|same place|same city|there too)\??\s*$", raw, flags=re.I):
            return f"what is the temperature in {ctx['place']}", True, "followup_weather_same"
        if re.search(r"\b(humidity|wind|forecast|temperature)\b", raw, flags=re.I) and " in " not in raw.lower():
            return f"what is the temperature in {ctx['place']}", True, "followup_weather_same"
    return None


def _rewrite_sql(raw: str, ctx: dict[str, Any], last_intent: str | None) -> tuple[str, bool, str] | None:
    lower = raw.lower()
    looks_write = any(k in lower for k in ("grade", "update", "change", "set ", "mark"))
    if not looks_write:
        if last_intent == "sql" and re.match(r"^\s*(list|show|again|the class|class list)\b", lower):
            return "SELECT * FROM class_records", True, "followup_sql_reread"
        return None

    grade_m = re.search(r"(?:grade\s*(?:to|=)|to\s+grade|to)\s*['\"]?([A-Fa-f][+-]?)['\"]?\s*$", raw)
    if not grade_m:
        grade_m = re.search(r"\bgrade\s+['\"]?([A-Fa-f])['\"]?", raw)
    if not grade_m:
        return None
    grade = grade_m.group(1).upper()

    roll = _deixis_roll(raw, ctx) or ctx.get("roll_no")
    students = ctx.get("students") or _students()
    for row in students:
        name = str(row.get("name") or "")
        first = name.split()[0].lower() if name else ""
        if first and first in lower:
            roll = row.get("roll_no")
            break
        if str(row.get("roll_no") or "").lower() in lower:
            roll = row.get("roll_no")
            break
    if not roll:
        roll = "CSE21"
    return (
        f"UPDATE class_records SET grade = '{grade}' WHERE roll_no = '{roll}'",
        True,
        "followup_sql_grade",
    )


def _rewrite_math(raw: str, ctx: dict[str, Any], last_intent: str | None) -> tuple[str, bool, str] | None:
    if last_intent != "math":
        return None
    base = ctx.get("last_number") or ctx.get("expression")
    if not base:
        return None
    m = re.match(
        r"^\s*(add|plus|minus|subtract|times|multiply(?:\s+by)?|divide(?:\s+by)?)\s+([-\d.]+)\s*$",
        raw,
        flags=re.I,
    )
    if not m:
        return None
    op = m.group(1).lower()
    n = m.group(2)
    symbol = "+"
    if op in {"minus", "subtract"}:
        symbol = "-"
    elif op.startswith("time") or op.startswith("mult"):
        symbol = "*"
    elif op.startswith("div"):
        symbol = "/"
    return f"Calculate {base}{symbol}{n}", True, "followup_math"


def _rewrite_knowledge(raw: str, ctx: dict[str, Any], last_intent: str | None) -> tuple[str, bool, str] | None:
    if last_intent != "knowledge" or not ctx.get("topic"):
        return None
    if re.match(r"^\s*(more|tell me more|what else|and then|continue)\b", raw, flags=re.I):
        topic = str(ctx["topic"])
        prompt = topic if topic.lower().startswith("who") else f"Who is {topic}"
        return prompt, True, "followup_knowledge"
    m = re.match(r"^\s*(?:and|what about|how about)\s+(.+?)\??\s*$", raw, flags=re.I)
    if m:
        return f"Who is {m.group(1).strip()}", True, "followup_knowledge_topic"
    return None


def _rewrite_code(raw: str, ctx: dict[str, Any], last_intent: str | None) -> tuple[str, bool, str] | None:
    if last_intent != "code":
        return None
    topic = ctx.get("code_topic") or ctx.get("topic") or "the previous program"
    lang = _detect_language(raw.lower())
    if re.search(r"\b(python|java|javascript|c\+\+|cpp)\b", raw.lower()) and len(raw) < 80:
        return f"{lang} code for {topic}", True, "followup_code_language"
    if re.match(r"^\s*(now in \w+|same in \w+|do it in \w+)\s*$", raw, flags=re.I):
        return f"{lang} code for {topic}", True, "followup_code_language"
    return None


class ChatSession:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or SESSION_PATH
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.session_id = "S" + uuid.uuid4().hex[:8].upper()
        self.turns: list[dict[str, Any]] = []
        self.context: dict[str, Any] | None = None
        self.policy = "normal"
        self.dare_left = 0
        self.dare_defect = "none"
        self.last_write: dict[str, Any] | None = None
        self._pending_write: dict[str, Any] | None = None
        self.load()

    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return
        self.session_id = str(data.get("session_id") or self.session_id)
        self.turns = list(data.get("turns") or [])
        self.context = data.get("context")
        self.policy = str(data.get("policy") or "normal")
        self.dare_left = int(data.get("dare_left") or 0)
        self.dare_defect = str(data.get("dare_defect") or "none")
        self.last_write = data.get("last_write")

    def save(self) -> None:
        body = {
            "session_id": self.session_id,
            "turns": self.turns[-40:],
            "context": self.context,
            "policy": self.policy,
            "dare_left": self.dare_left,
            "dare_defect": self.dare_defect,
            "last_write": self.last_write,
        }
        with self._lock:
            self.path.write_text(json.dumps(body, indent=2, default=str), encoding="utf-8")

    def reset(self) -> dict[str, Any]:
        self.session_id = "S" + uuid.uuid4().hex[:8].upper()
        self.turns = []
        self.context = None
        self.policy = "normal"
        self.dare_left = 0
        self.dare_defect = "none"
        self.last_write = None
        self.save()
        return self.snapshot()

    def snapshot(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "n": len(self.turns),
            "turns": self.turns,
            "context": self.context,
            "policy": self.policy,
            "dare_left": self.dare_left,
            "dare_defect": self.dare_defect,
        }

    def pending(self) -> dict[str, Any] | None:
        for turn in reversed(self.turns):
            if turn.get("pending_verify") and turn.get("pending_id"):
                return turn
        return None

    def interpret(self, prompt: str) -> dict[str, Any]:
        raw = (prompt or "").strip()
        low = raw.lower()
        pend = self.pending()
        if pend and re.match(r"^\s*(yes|y|ok|okay|approve|save it|yes save(?: it)?|do it|confirm)\s*[.!]?\s*$", raw, flags=re.I):
            return {"kind": "approve", "pending_id": pend["pending_id"], "prompt": raw}
        if pend and re.match(r"^\s*(no|n|reject|cancel|don'?t|do not|nope)\s*[.!]?\s*$", raw, flags=re.I):
            return {"kind": "reject", "pending_id": pend["pending_id"], "prompt": raw}
        if re.search(r"this chat[:\s]+reads?-?only|reads? only(?:\s+chat)?", low):
            return {"kind": "policy", "policy": "reads_only", "prompt": raw}
        if re.search(r"this chat[:\s]+(you decide writes|writes ok|allow writes)", low):
            return {"kind": "policy", "policy": "normal", "prompt": raw}
        dm = re.search(
            r"(?:inject|dare)(?:\s+the\s+next\s+(\d+)\s+turns?)?[:\s]+(wrong tool|empty|broken params|mutated(?: endpoint)?)",
            low,
        )
        if dm:
            n = int(dm.group(1) or 3)
            kind = dm.group(2)
            defect = "wrong_tool_selection"
            if "empty" in kind or "broken" in kind:
                defect = "invalid_parameters"
            elif "mutat" in kind:
                defect = "persistent_failure_loop"
            return {"kind": "dare", "dare_left": n, "dare_defect": defect, "prompt": raw}
        if re.search(r"\bsame\b.*\b(off|controller off)\b|\bagain with(?: the)? controller off\b", low):
            last = (self.context or {}).get("query") or (self.turns[-1]["resolved"] if self.turns else "")
            from core.tools import is_mutating_sql

            if last and is_mutating_sql(last):
                return {
                    "kind": "info",
                    "prompt": raw,
                    "answer": "I will not replay a class-register write with the controller off — that would skip approval.",
                }
            resolved = self.turns[-1]["resolved"] if self.turns else raw
            return {
                "kind": "execute",
                "prompt": resolved,
                "user": raw,
                "rewritten": True,
                "rewrite_reason": "replay_controller_off",
                "assurance": False,
            }
        ctx = dict(self.context or {})
        if self.last_write:
            ctx["last_write"] = self.last_write
        resolved, rewritten, why = resolve_followup(raw, ctx if ctx else None)
        return {
            "kind": "execute",
            "prompt": resolved,
            "user": raw,
            "rewritten": rewritten,
            "rewrite_reason": why,
            "assurance": None,
        }

    def resolve(self, prompt: str) -> tuple[str, bool, str]:
        ctx = dict(self.context or {})
        if self.last_write:
            ctx["last_write"] = self.last_write
        return resolve_followup(prompt, ctx if ctx else None)

    def record_turn(
        self,
        *,
        user: str,
        resolved: str,
        rewritten: bool,
        rewrite_reason: str,
        payload: dict[str, Any],
        result: Any,
    ) -> dict[str, Any]:
        turn = {
            "user": user,
            "resolved": resolved,
            "rewritten": rewritten,
            "rewrite_reason": rewrite_reason,
            "task_id": payload.get("task_id"),
            "intent": payload.get("intent"),
            "answer": payload.get("answer"),
            "assurance_action": payload.get("assurance_action"),
            "status": payload.get("status"),
            "is_local": payload.get("is_local"),
            "model_used": payload.get("model_used"),
            "pending_verify": payload.get("pending_verify"),
            "pending_id": payload.get("pending_id"),
            "controller_says": payload.get("controller_says"),
            "route": "local" if payload.get("is_local") else "cloud",
        }
        self.turns.append(turn)
        diffs = ((payload.get("write_preview") or {}).get("diffs") or [])
        if payload.get("pending_verify") and diffs:
            d0 = diffs[0]
            self._pending_write = {
                "roll_no": d0.get("roll_no"),
                "before_grade": (d0.get("before") or {}).get("grade"),
                "after_grade": (d0.get("after") or {}).get("grade"),
            }
        if payload.get("status") != "ERROR":
            self.context = context_from_turn(resolved=resolved, result=result)
            if self.last_write:
                self.context["last_write"] = self.last_write
        self.save()
        return turn

    def record_approve(self, *, pending_id: str, payload: dict[str, Any], result: Any) -> None:
        resolved = ""
        found = False
        for turn in reversed(self.turns):
            if turn.get("pending_id") == pending_id:
                turn["pending_verify"] = False
                turn["status"] = payload.get("status")
                turn["answer"] = payload.get("answer")
                turn["assurance_action"] = payload.get("assurance_action")
                resolved = turn.get("resolved") or resolved
                found = True
                break
        if self._pending_write:
            self.last_write = dict(self._pending_write)
            self._pending_write = None
        if not found:
            self.turns.append(
                {
                    "user": "(approved write)",
                    "resolved": payload.get("user_input") or "",
                    "rewritten": False,
                    "rewrite_reason": "approve",
                    "task_id": payload.get("task_id"),
                    "intent": payload.get("intent"),
                    "answer": payload.get("answer"),
                    "assurance_action": payload.get("assurance_action"),
                    "status": payload.get("status"),
                    "is_local": payload.get("is_local"),
                    "model_used": payload.get("model_used"),
                    "pending_verify": False,
                    "pending_id": pending_id,
                    "route": "local" if payload.get("is_local") else "cloud",
                }
            )
        if resolved:
            self.context = context_from_turn(resolved=resolved, result=result)
            if self.last_write:
                self.context["last_write"] = self.last_write
        self.save()
