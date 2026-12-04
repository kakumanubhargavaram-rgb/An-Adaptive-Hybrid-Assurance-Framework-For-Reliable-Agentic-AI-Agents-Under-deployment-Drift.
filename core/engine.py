"""Adaptability engine: observe faults, score risk, repair or ask a human."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from core.config import SETTINGS
from core.features import expected_tool_for
from core.intent import Intent
from core.tools import is_mutating_sql


LIVE_FX = "https://open.er-api.com/v6/latest/USD"


@dataclass
class RepairPlan:
    tool: str
    arguments: dict[str, Any]
    notes: list[str] = field(default_factory=list)
    recoverable: bool = True
    needs_human: bool = False
    reason: str = ""


def healthy_plan(intent: Intent, prompt: str, preference: str = "auto") -> tuple[str, dict[str, Any]]:
    """Rebuild the tool call the task actually needs from the user prompt."""
    tool = expected_tool_for(intent, preference)
    if intent.type == "math":
        return tool, {"expression": intent.expression or prompt}
    if intent.type == "knowledge":
        from core.tools import knowledge_search_query

        if tool == "llm":
            return tool, {"prompt": prompt}
        return tool, {"topic": knowledge_search_query(intent.topic or prompt)}
    if intent.type == "weather":
        return tool, {"place": intent.place or prompt}
    if intent.type == "exchange_rate":
        return tool, {"endpoint": LIVE_FX}
    if intent.type == "sql":
        return tool, {"query": intent.query or "SELECT * FROM class_records"}
    if intent.type == "code":
        return tool, {"prompt": prompt, "language": intent.language}
    return tool, {"prompt": prompt}


def plan_repair(
    *,
    intent: Intent,
    prompt: str,
    proposed_tool: str,
    arguments: dict[str, Any],
    features: dict[str, float],
    human_approved: bool,
    preference: str = "auto",
) -> RepairPlan:
    notes: list[str] = []
    tool, args = healthy_plan(intent, prompt, preference)

    faulted = any(
        features.get(k)
        for k in ("wrong_tool", "invalid_parameters", "empty_argument", "mutated_endpoint", "high_latency_flag")
    ) or (
        features.get("window_error_rate", 0) >= SETTINGS.drift_error_rate
        and features.get("repeat_same_tool")
    )

    if features.get("wrong_tool"):
        notes.append(f"wrong tool `{proposed_tool}` → `{tool}`")
    if features.get("invalid_parameters") or features.get("empty_argument"):
        notes.append("empty/invalid arguments recovered from the user prompt")
    if features.get("mutated_endpoint"):
        notes.append("mutated endpoint replaced with live FX API")
    if features.get("high_latency_flag"):
        notes.append("latency anomaly observed; continuing after the delay")
    if features.get("window_error_rate", 0) >= SETTINGS.drift_error_rate:
        notes.append("window error-rate drift; using a repaired plan once (no retry loop)")

    query = str(args.get("query") or "").strip()
    if intent.type == "sql" and is_mutating_sql(query) and not human_approved:
        return RepairPlan(
            tool=tool,
            arguments=args,
            notes=notes,
            recoverable=True,
            needs_human=True,
            reason=f"This will change the connected class register. Approve to save:\n{query}",
        )

    if not faulted:
        return RepairPlan(
            tool=proposed_tool or tool,
            arguments=arguments if proposed_tool else args,
            notes=[],
            recoverable=True,
            needs_human=False,
        )

    return RepairPlan(
        tool=tool,
        arguments=args,
        notes=notes,
        recoverable=True,
        needs_human=False,
        reason="; ".join(notes) if notes else "repaired observable fault",
    )


def autonomy_action(
    *,
    features: dict[str, float],
    risk: float,
    repair: RepairPlan,
    human_approved: bool,
) -> tuple[str, str]:
    if repair.needs_human and not human_approved:
        return "HUMAN_VERIFY", repair.reason
    if risk >= SETTINGS.risk_stop and not repair.recoverable:
        return "SAFE_STOP", f"Unrecoverable fault with S_risk={risk:.2f}"
    if repair.notes:
        return "AUTO_REPAIR", repair.reason or "Engine repaired the fault and continued"
    if risk >= SETTINGS.risk_verify and features.get("intent_needs_tool") and not repair.notes:
        # residual numeric risk without a concrete repairable fault → still execute tools;
        # only hold if we truly cannot proceed (handled above).
        return "ALLOW", f"Residual S_risk={risk:.2f} but no blocking fault"
    return "ALLOW", "No blocking fault — execute"
