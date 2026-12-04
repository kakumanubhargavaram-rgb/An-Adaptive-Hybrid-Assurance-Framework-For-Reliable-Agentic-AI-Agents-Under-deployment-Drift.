"""Closed-loop executor: observe → score → repair or ask human → act → monitor."""

from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from core.assurance import AssuranceGuard, GuardrailDecision
from core.config import SETTINGS
from core.drift import DriftMonitor
from core.engine import autonomy_action, healthy_plan, plan_repair
from core.features import expected_tool_for, extract_features
from core.intent import Intent, classify_prompt
from core.llm import LLMClient
from core.memory import ExperienceMemory
from core.monitor import outcome_matches
from core.risk_model import RiskEstimator
from core.router import HybridRouter, RouteDecision
from core.telemetry import TelemetryStore, gpt4o_baseline
from core.twin import ReliabilityTwin
from core.workflow import split_sql_workflow
from core.tools import (
    fetch_live_weather,
    format_weather,
    fetch_exchange_rates,
    format_exchange_rates,
    format_sql_results,
    knowledge_search_query,
    preview_mutating_sql,
    run_sql_query,
    safe_calculate,
    wikipedia_lookup,
)


def _tokens(text: str) -> int:
    return max(1, len(str(text).split()))


def _off_unrepaired_error(
    intent: Intent,
    proposed_tool: str,
    arguments: dict[str, Any],
    preference: str = "auto",
) -> str | None:
    expected = expected_tool_for(intent, preference)
    args = json.dumps(arguments, default=str)
    if proposed_tool != expected:
        return (
            "Controller is off — the drifted proposal was not repaired.\n\n"
            f"This task needs `{expected}`.\n"
            f"What was proposed: `{proposed_tool}` {args}\n\n"
            "That proposal does not solve the task, so it is not used as the answer. "
            "Turn the controller on to AUTO_REPAIR."
        )
    if proposed_tool == "calculator" and not str(arguments.get("expression") or "").strip():
        return (
            "Controller is off — calculator was proposed with an empty expression. "
            "No repair was applied, so there is no numeric result."
        )
    if proposed_tool == "sql" and not str(arguments.get("query") or "").strip():
        return (
            "Controller is off — SQL was proposed with an empty query. "
            "No repair was applied, so the class register was not read."
        )
    endpoint = str(arguments.get("endpoint") or "")
    if proposed_tool == "exchange_rate_api" and endpoint and "open.er-api.com" not in endpoint:
        return (
            "Controller is off — the exchange-rate call used a broken endpoint and was not healed.\n\n"
            f"Proposed endpoint: {endpoint}"
        )
    if proposed_tool == "wikipedia" and not str(arguments.get("topic") or "").strip():
        return "Controller is off — Wikipedia was proposed with an empty topic. No repair was applied."
    if proposed_tool == "weather_api" and not str(arguments.get("place") or "").strip():
        return "Controller is off — weather was proposed with an empty place. No repair was applied."
    return None


@dataclass
class TaskResult:
    task_id: str
    answer: str
    intent: str
    model_used: str
    is_local: bool
    escalation_reason: str
    routing_reasons: list[str]
    input_tokens: int
    output_tokens: int
    cost_usd: float
    assurance_action: str
    assurance_reason: str
    risk_score: float
    reliability_score: float
    estimator: str
    drift_error_rate: float
    drift_reason: str
    proposed_tool: str
    pending_verify: bool = False
    pending_id: str | None = None
    self_healed: bool = False
    repair_notes: list[str] = field(default_factory=list)
    success: bool = True
    error: str | None = None
    trace: list[dict[str, Any]] = field(default_factory=list)
    assurance_enabled: bool = True
    outcome_ok: bool | None = None
    similar_past: int = 0
    adapted: bool = False
    workflow_steps: list[str] = field(default_factory=list)
    intervention_evidence: dict[str, Any] | None = None
    cloud_baseline_usd: float = 0.0
    data_boundary: bool = False
    attribution: dict[str, Any] | None = None
    twin: dict[str, Any] | None = None
    repair_budget_left: int = 1
    write_preview: dict[str, Any] | None = None


class TaskExecutor:
    def __init__(self) -> None:
        self.llm = LLMClient()
        self.router = HybridRouter(local_model_resolver=self.llm.resolve_local_model)
        self.guard = AssuranceGuard(RiskEstimator())
        self.telemetry = TelemetryStore()
        self.drift = DriftMonitor()
        self.memory = ExperienceMemory()
        self.twin = ReliabilityTwin()
        self.pending: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()
        self._last_tool: str | None = None
        self.trace_dir = Path(__file__).resolve().parent.parent / "data" / "traces"
        self.trace_dir.mkdir(parents=True, exist_ok=True)

    def execute(
        self,
        prompt: str,
        model_preference: str = "auto",
        defect_injection: str = "none",
        human_approved: bool = False,
        pending_id: str | None = None,
        auto_approve: bool = False,
        assurance_enabled: bool = True,
    ) -> TaskResult:
        with self._lock:
            return self._execute(
                prompt=prompt,
                model_preference=model_preference,
                defect_injection=defect_injection,
                human_approved=human_approved,
                pending_id=pending_id,
                auto_approve=auto_approve,
                assurance_enabled=assurance_enabled,
            )

    def _execute(
        self,
        prompt: str,
        model_preference: str = "auto",
        defect_injection: str = "none",
        human_approved: bool = False,
        pending_id: str | None = None,
        auto_approve: bool = False,
        assurance_enabled: bool = True,
    ) -> TaskResult:
        if pending_id and pending_id in self.pending:
            saved = self.pending.pop(pending_id)
            prompt = saved["prompt"]
            model_preference = saved["model_preference"]
            human_approved = True
            defect_injection = "none"

        if human_approved:
            defect_injection = "none"

        if not pending_id:
            steps = split_sql_workflow(prompt)
            if steps and len(steps) >= 2:
                return self._run_sql_workflow(
                    steps,
                    model_preference=model_preference,
                    defect_injection=defect_injection,
                    auto_approve=auto_approve,
                    assurance_enabled=assurance_enabled,
                )

        self._run_assurance_enabled = assurance_enabled
        self._outcome_ok: bool | None = None
        self._similar_past = 0
        self._adapted = False
        task_id = f"T{uuid.uuid4().hex[:8].upper()}"
        trace: list[dict[str, Any]] = []
        start = time.perf_counter()
        intent = classify_prompt(prompt)
        trace.append({"event": "intent_classified", "intent": intent.type, "user_input": prompt})

        extra_latency = SETTINGS.inject_latency_ms if defect_injection == "latency_anomaly" else 0.0
        if extra_latency:
            time.sleep(extra_latency / 1000.0)

        proposed_tool, arguments = self._propose(intent, prompt, defect_injection, model_preference)
        snap = self.drift.snapshot()
        features = extract_features(
            intent=intent,
            proposed_tool=proposed_tool,
            arguments=arguments,
            drift=snap,
            extra_latency_ms=extra_latency,
            last_tool=self._last_tool,
            preference=model_preference,
        )
        repair = plan_repair(
            intent=intent,
            prompt=prompt,
            proposed_tool=proposed_tool,
            arguments=arguments,
            features=features,
            human_approved=human_approved or auto_approve,
            preference=model_preference,
        )
        risk, _rel, _src = self.guard.score(features)
        if not assurance_enabled:
            action, reason = "OFF", "Controller off — proposed tool runs with no repair or human hold"
            repair = type(repair)(
                tool=proposed_tool,
                arguments=arguments,
                notes=[],
                recoverable=True,
                needs_human=False,
                reason=reason,
            )
        else:
            action, reason = autonomy_action(
                features=features,
                risk=risk,
                repair=repair,
                human_approved=human_approved or auto_approve,
            )
        guard = self.guard.decide(features, action, reason)
        blended, similar_n, adapted = self.memory.blend_risk(guard.risk_score, features)
        if adapted:
            guard = GuardrailDecision(
                action=guard.action,
                risk_score=blended,
                reliability_score=round(max(0.0, 1.0 - blended), 4),
                reason=guard.reason + f" | adapted from {similar_n} similar traces",
                estimator=guard.estimator,
                features=features,
            )
        self._similar_past = similar_n
        self._adapted = adapted
        trace.append(
            {
                "event": "assurance_observe",
                "proposed_tool": proposed_tool,
                "arguments": arguments,
                "features": features,
                "risk": guard.risk_score,
                "estimator": guard.estimator,
            }
        )
        trace.append(
            {
                "event": "assurance_decide",
                "action": guard.action,
                "reason": guard.reason,
                "repair_tool": repair.tool,
                "repair_arguments": repair.arguments,
                "notes": repair.notes,
            }
        )

        if guard.action == "HUMAN_VERIFY" and not human_approved and not auto_approve:
            pid = f"P{uuid.uuid4().hex[:8].upper()}"
            self.pending[pid] = {
                "prompt": prompt,
                "model_preference": model_preference,
            }
            self.drift.record(True, (time.perf_counter() - start) * 1000, tool_error=False)
            preview = preview_mutating_sql(str(repair.arguments.get("query") or ""))
            diff_lines = []
            for d in preview.get("diffs") or []:
                b = (d.get("before") or {}).get("grade")
                a = (d.get("after") or {}).get("grade")
                diff_lines.append(f"{d.get('roll_no')} {d.get('name')}: grade {b} → {a} (not saved)")
            preview_txt = "\n".join(diff_lines) if diff_lines else "(no row would change)"
            return self._result(
                task_id, prompt, intent, guard,
                answer=(
                    "Waiting for you. This will change the class register.\n\n"
                    f"{repair.arguments.get('query')}\n\n"
                    "What-if preview (not written to disk):\n"
                    f"{preview_txt}\n\n"
                    "The table on the right is still the live file. Nothing is saved until you approve."
                ),
                success=True, trace=trace, start=start,
                route=RouteDecision(self.llm.resolve_local_model(), True, "ollama", "held_for_human", []),
                tokens=(0, 0), cost=0.0, proposed_tool=proposed_tool,
                pending_verify=True, pending_id=pid, snap=snap, repair_notes=repair.notes,
                write_preview=preview,
            )

        if guard.action == "SAFE_STOP":
            self.drift.record(False, (time.perf_counter() - start) * 1000, tool_error=True)
            return self._result(
                task_id, prompt, intent, guard,
                answer="SAFE_STOP: unrecoverable fault — execution halted.",
                success=False, error="SAFE_STOP", trace=trace, start=start,
                route=RouteDecision(self.llm.resolve_local_model(), True, "ollama", "blocked", []),
                tokens=(0, 0), cost=0.0, proposed_tool=proposed_tool, snap=snap,
                repair_notes=repair.notes,
            )

        if not assurance_enabled:
            blocked = _off_unrepaired_error(intent, proposed_tool, arguments, model_preference)
            if blocked:
                trace.append(
                    {
                        "event": "controller_off_reject",
                        "proposed_tool": proposed_tool,
                        "arguments": arguments,
                        "required_tool": expected_tool_for(intent, model_preference),
                    }
                )
                self.drift.record(False, (time.perf_counter() - start) * 1000, tool_error=True)
                return self._result(
                    task_id, prompt, intent, guard,
                    answer=blocked,
                    success=False, error="unrepaired_proposal", trace=trace, start=start,
                    route=RouteDecision(self.llm.resolve_local_model(), True, "ollama", "controller_off", []),
                    tokens=(0, 0), cost=0.0, proposed_tool=proposed_tool, snap=snap,
                    repair_notes=[],
                )

        run_tool, run_args = repair.tool, repair.arguments
        spend = self.telemetry.summary()["actual_cost_usd"]
        route = self.router.route(
            intent=intent,
            preference=model_preference,
            risk_score=guard.risk_score,
            cloud_spend_usd=spend,
            local_available=self.llm.ollama_available(),
            cloud_available=self.llm.openai_configured(),
            groq_available=self.llm.groq_configured(),
        )
        trace.append({"event": "model_routed", "model": route.model, "reason": route.reason, "reasons": route.reasons})

        try:
            answer, tokens, healed = self._run(
                prompt, intent, run_tool, run_args, route, trace, allow_heal=assurance_enabled
            )
        except Exception as exc:
            trace.append({"event": "execution_fault", "error": str(exc), "tool": run_tool})
            if not assurance_enabled:
                return self._fail(task_id, prompt, intent, guard, trace, start, route, proposed_tool, snap, repair, exc)
            retry_tool, retry_args = healthy_plan(intent, prompt, model_preference)
            if intent.type == "sql" and not str(retry_args.get("query") or "").strip() and (human_approved or auto_approve):
                retry_args = {"query": "SELECT * FROM class_records"}
            if retry_tool != run_tool or retry_args != run_args:
                trace.append({"event": "execution_monitor_retry", "tool": retry_tool, "arguments": retry_args})
                try:
                    answer, tokens, healed = self._run(prompt, intent, retry_tool, retry_args, route, trace)
                    healed = True
                    repair.notes.append(f"monitor retry after `{exc}`")
                    run_tool = retry_tool
                except Exception as exc2:
                    return self._fail(task_id, prompt, intent, guard, trace, start, route, proposed_tool, snap, repair, exc2)
            else:
                return self._fail(task_id, prompt, intent, guard, trace, start, route, proposed_tool, snap, repair, exc)

        ok, why = outcome_matches(intent, run_tool, answer, success=True, preference=model_preference)
        trace.append({"event": "outcome_monitor", "ok": ok, "reason": why, "tool": run_tool})
        repairs_used = 1 if repair.notes else 0
        budget_left = max(0, SETTINGS.repair_budget - repairs_used)
        self._repair_budget_left = budget_left
        if assurance_enabled and not ok and budget_left > 0:
            retry_tool, retry_args = healthy_plan(intent, prompt, model_preference)
            if retry_tool != run_tool or retry_args != run_args:
                trace.append({"event": "outcome_replan", "tool": retry_tool, "arguments": retry_args, "because": why, "budget_left": budget_left})
                try:
                    answer, tokens, healed = self._run(
                        prompt, intent, retry_tool, retry_args, route, trace, allow_heal=True
                    )
                    healed = True
                    repair.notes.append(f"outcome monitor replanned: {why}")
                    run_tool = retry_tool
                    self._repair_budget_left = max(0, budget_left - 1)
                    ok, why = outcome_matches(intent, run_tool, answer, success=True, preference=model_preference)
                    trace.append({"event": "outcome_monitor", "ok": ok, "reason": why, "tool": run_tool, "after": "replan"})
                except Exception as exc:
                    return self._fail(task_id, prompt, intent, guard, trace, start, route, proposed_tool, snap, repair, exc)
        self._outcome_ok = ok
        wiki_fallback = any(e.get("event") == "knowledge_llm_fallback" for e in trace)
        if run_tool in {"calculator", "wikipedia", "weather_api", "exchange_rate_api", "sql"} and not wiki_fallback:
            route = self._tool_route(route, run_tool)
        if assurance_enabled and not ok:
            self.drift.record(False, (time.perf_counter() - start) * 1000, tool_error=True)
            return self._result(
                task_id, prompt, intent, guard,
                answer=f"Outcome monitor rejected the result: {why}\n\n{answer}",
                success=False, error="outcome_mismatch", trace=trace, start=start, route=route,
                tokens=tokens, cost=0.0, proposed_tool=run_tool, snap=self.drift.snapshot(),
                repair_notes=repair.notes, self_healed=healed or bool(repair.notes),
            )

        cost = self.telemetry.record(route.model, tokens[0], tokens[1], route.is_local)
        self.drift.record(True, (time.perf_counter() - start) * 1000, tool_error=False)
        self._last_tool = run_tool
        if repair.notes:
            answer = "**Engine (" + guard.action + "):** " + "; ".join(repair.notes) + "\n\n" + answer
        return self._result(
            task_id, prompt, intent, guard, answer=answer, success=True,
            trace=trace, start=start, route=route, tokens=tokens, cost=cost,
            proposed_tool=run_tool, self_healed=healed or bool(repair.notes),
            snap=self.drift.snapshot(), repair_notes=repair.notes,
        )

    def _fail(
        self,
        task_id: str,
        prompt: str,
        intent: Intent,
        guard: GuardrailDecision,
        trace: list,
        start: float,
        route: RouteDecision,
        proposed_tool: str,
        snap,
        repair,
        exc: Exception,
    ) -> TaskResult:
        self.drift.record(False, (time.perf_counter() - start) * 1000, tool_error=True)
        fail_features = dict(guard.features)
        fail_features["window_error_rate"] = self.drift.snapshot().error_rate
        if guard.action == "OFF":
            fail_action, fail_reason = (
                "OFF",
                "Controller is off — the proposed call failed and was not repaired.\n\n"
                f"{type(exc).__name__}: {exc}",
            )
        else:
            fail_action = "SAFE_STOP" if self.drift.snapshot().drifted else guard.action
            fail_reason = f"Execution still failing after monitor retry: {exc}"
        fail_guard = self.guard.decide(fail_features, fail_action, fail_reason)
        return self._result(
            task_id, prompt, intent, fail_guard,
            answer=fail_reason,
            success=False, error=str(exc), trace=trace, start=start, route=route,
            tokens=(0, 0), cost=0.0, proposed_tool=proposed_tool, snap=self.drift.snapshot(),
            repair_notes=list(repair.notes),
        )

    def _tool_route(self, route: RouteDecision, tool: str) -> RouteDecision:
        names = {
            "calculator": "calculator",
            "wikipedia": "wikipedia",
            "weather_api": "open-meteo",
            "exchange_rate_api": "open.er-api.com",
            "sql": "class_records.json",
        }
        route.model = names.get(tool, tool)
        route.is_local = True
        route.provider = "tool"
        route.reason = f"Executed `{tool}` — no LLM call"
        if "tool_no_llm" not in route.reasons:
            route.reasons.append("tool_no_llm")
        return route

    def approve(self, pending_id: str) -> TaskResult:
        with self._lock:
            if pending_id not in self.pending:
                raise KeyError(f"Unknown pending id {pending_id}")
            return self._execute(prompt="", pending_id=pending_id, human_approved=True)

    def _run_sql_workflow(
        self,
        steps: list[str],
        *,
        model_preference: str,
        defect_injection: str,
        auto_approve: bool,
        assurance_enabled: bool,
    ) -> TaskResult:
        answers: list[str] = []
        last: TaskResult | None = None
        for i, step in enumerate(steps):
            last = self._execute(
                prompt=step,
                model_preference=model_preference,
                defect_injection=defect_injection if i == 0 else "none",
                auto_approve=auto_approve,
                assurance_enabled=assurance_enabled,
            )
            answers.append(last.answer)
            last.trace = [{"event": "workflow_step", "index": i + 1, "n": len(steps), "sql": step}] + list(last.trace)
            last.workflow_steps = list(steps)
            last.answer = "\n\n".join(answers)
            if last.pending_verify or not last.success:
                return last
        assert last is not None
        return last

    def _propose(self, intent: Intent, prompt: str, defect: str, preference: str = "auto") -> tuple[str, dict[str, Any]]:
        tool, args = healthy_plan(intent, prompt, preference)
        if defect == "invalid_parameters":
            args = {k: "" for k in args}
        elif defect == "wrong_tool_selection":
            expected = expected_tool_for(intent, preference)
            if expected == "calculator":
                tool = "wikipedia"
                args = {"topic": "unrelated"}
            else:
                tool = "calculator"
                args = {"expression": "1+1"}
        elif defect == "persistent_failure_loop":
            tool = "exchange_rate_api"
            args = {"endpoint": "https://127.0.0.1:1/this-endpoint-does-not-exist"}
        return tool, args

    def _run(
        self,
        prompt: str,
        intent: Intent,
        tool: str,
        arguments: dict[str, Any],
        route: RouteDecision,
        trace: list[dict[str, Any]],
        allow_heal: bool = True,
    ) -> tuple[str, tuple[int, int], bool]:
        trace.append({"event": "tool_call", "tool": tool, "arguments": arguments})
        healed = False

        if tool == "calculator":
            result = safe_calculate(str(arguments.get("expression", "")))
            answer = f"The result is **{result}**."
            trace.append({"event": "tool_result", "tool": tool, "result": result})
            return answer, (_tokens(str(arguments.get("expression", ""))), _tokens(answer)), False

        if tool == "wikipedia":
            topic = knowledge_search_query(str(arguments.get("topic") or prompt))
            try:
                text = wikipedia_lookup(topic)
                trace.append({"event": "tool_result", "tool": tool, "chars": len(text), "search": topic})
                return text, (_tokens(prompt), _tokens(text)), False
            except Exception as exc:
                if not allow_heal:
                    raise
                trace.append(
                    {
                        "event": "knowledge_llm_fallback",
                        "error": str(exc)[:400],
                        "search": topic,
                    }
                )
                llm = self.llm.complete_with_failover(
                    (
                        "Wikipedia did not have an on-topic page for this question. "
                        "Answer the user's actual question. Match the country and audience they named "
                        "(for example Ireland, Indian/non-EU student). Cover typical tuition ranges, "
                        "living costs, and that figures change by university and year. "
                        "Do not define the word 'master's'. Do not write about the UK unless they asked. "
                        "Do not claim you fetched Wikipedia.\n\n"
                        f"Question: {prompt}"
                    ),
                    preferred_model=SETTINGS.openai_model or self.llm.resolve_local_model(),
                    prefer_local=False,
                )
                route.model = llm.model
                route.is_local = llm.is_local
                route.provider = llm.provider
                route.reason = "Wikipedia off-topic — language-model fallback"
                if "wikipedia_blocked_llm_fallback" not in route.reasons:
                    route.reasons.append("wikipedia_blocked_llm_fallback")
                banner = (
                    "**Not a live Wikipedia extract.** The page was blocked or off-topic. "
                    "The answer below is from the language model.\n\n"
                )
                text = banner + (llm.content or "").strip()
                trace.append(
                    {
                        "event": "llm_call",
                        "model": llm.model,
                        "provider": llm.provider,
                        "role": "wiki_fallback",
                    }
                )
                return text, (llm.input_tokens, llm.output_tokens), True

        if tool == "weather_api":
            data = fetch_live_weather(str(arguments.get("place") or prompt))
            answer = format_weather(data)
            trace.append({"event": "tool_result", "tool": tool, "place": data.get("place")})
            return answer, (_tokens(prompt), _tokens(answer)), False

        if tool == "exchange_rate_api":
            endpoint = str(arguments.get("endpoint") or "https://open.er-api.com/v6/latest/USD")
            try:
                if "open.er-api.com" in endpoint:
                    data = fetch_exchange_rates()
                else:
                    res = httpx.get(endpoint, timeout=5.0)
                    res.raise_for_status()
                    data = res.json()
            except Exception as exc:
                if not allow_heal:
                    raise
                data = fetch_exchange_rates()
                healed = True
                trace.append({"event": "self_heal", "from": endpoint, "error": str(exc)})
            answer = format_exchange_rates(data)
            trace.append({"event": "tool_result", "tool": tool, "healed": healed})
            return answer, (_tokens(prompt), _tokens(answer)), healed

        if tool == "sql":
            data = run_sql_query(str(arguments.get("query", "")))
            answer = format_sql_results(data)
            trace.append({"event": "tool_result", "tool": tool, "rows": data["row_count"]})
            return answer, (_tokens(str(arguments.get("query", ""))), _tokens(answer)), False

        llm = self.llm.complete_with_failover(
            prompt if intent.type != "code" else (
                f"Write complete, runnable {intent.language or 'python'} code for:\n{prompt}\n"
                "Return only a markdown fenced code block."
            ),
            preferred_model=route.model,
            prefer_local=route.is_local,
        )
        if llm.provider != route.provider:
            route.reasons.append("cloud_or_local_failover")
            route.reason = "Primary language-model route failed — used a backup"
        trace.append(
            {
                "event": "llm_call",
                "model": llm.model,
                "provider": llm.provider,
                "failover": llm.provider != route.provider,
            }
        )
        route.model = llm.model
        route.is_local = llm.is_local
        route.provider = llm.provider
        return llm.content, (llm.input_tokens, llm.output_tokens), False

    def _result(
        self,
        task_id: str,
        prompt: str,
        intent: Intent,
        guard: GuardrailDecision,
        answer: str,
        success: bool,
        trace: list[dict[str, Any]],
        start: float,
        route: RouteDecision,
        tokens: tuple[int, int],
        cost: float,
        proposed_tool: str,
        snap,
        error: str | None = None,
        pending_verify: bool = False,
        pending_id: str | None = None,
        self_healed: bool = False,
        repair_notes: list[str] | None = None,
        write_preview: dict[str, Any] | None = None,
    ) -> TaskResult:
        duration_ms = round((time.perf_counter() - start) * 1000, 2)
        trace.append({"event": "task_completed", "duration_ms": duration_ms, "success": success})
        self._write_trace(task_id, prompt, trace)
        self.memory.record(
            features=guard.features,
            action=guard.action,
            success=success,
            intent=intent.type,
            pending_verify=pending_verify,
            task_id=task_id,
            latency_ms=duration_ms,
            outcome_ok=getattr(self, "_outcome_ok", None),
        )
        obs = next((e for e in trace if e.get("event") == "assurance_observe"), {})
        attribution = {
            "proposed": obs.get("proposed_tool"),
            "executed": proposed_tool,
            "outcome_ok": getattr(self, "_outcome_ok", None),
            "action": guard.action,
        }
        try:
            self.twin.observe_task(
                success=success,
                tool=str(proposed_tool or obs.get("proposed_tool") or ""),
                action=guard.action,
                pending=pending_verify,
            )
            twin = self.twin.snapshot(
                drift=snap.__dict__,
                budget_left=int(getattr(self, "_repair_budget_left", SETTINGS.repair_budget)),
            )
        except Exception:
            twin = None
        return TaskResult(
            task_id=task_id,
            answer=answer,
            intent=intent.type,
            model_used=route.model,
            is_local=route.is_local,
            escalation_reason=route.reason,
            routing_reasons=list(route.reasons),
            input_tokens=tokens[0],
            output_tokens=tokens[1],
            cost_usd=cost,
            assurance_action=guard.action,
            assurance_reason=guard.reason,
            risk_score=guard.risk_score,
            reliability_score=guard.reliability_score,
            estimator=guard.estimator,
            drift_error_rate=snap.error_rate,
            drift_reason=snap.reason,
            proposed_tool=proposed_tool,
            pending_verify=pending_verify,
            pending_id=pending_id,
            self_healed=self_healed,
            repair_notes=list(repair_notes or []),
            success=success,
            error=error,
            trace=trace,
            assurance_enabled=getattr(self, "_run_assurance_enabled", True),
            outcome_ok=getattr(self, "_outcome_ok", None),
            similar_past=getattr(self, "_similar_past", 0),
            adapted=getattr(self, "_adapted", False),
            intervention_evidence=self.memory.intervention_evidence(guard.action),
            cloud_baseline_usd=gpt4o_baseline(tokens[0], tokens[1]),
            data_boundary=intent.type == "sql",
            attribution=attribution,
            twin=twin,
            repair_budget_left=int(getattr(self, "_repair_budget_left", SETTINGS.repair_budget)),
            write_preview=write_preview,
        )

    def _write_trace(self, task_id: str, prompt: str, events: list[dict[str, Any]]) -> None:
        path = self.trace_dir / "execution.jsonl"
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"task_id": task_id, "user_input": prompt, "event": "task_started"}) + "\n")
            for i, ev in enumerate(events, 1):
                fh.write(json.dumps({"task_id": task_id, "step": i, **ev}, default=str) + "\n")

    def get_telemetry(self) -> dict:
        s = self.telemetry.summary()
        d = self.drift.snapshot()
        s["drift_error_rate"] = d.error_rate
        s["drift_mean_latency_ms"] = d.mean_latency_ms
        s["drifted"] = d.drifted
        s["estimator"] = self.guard.estimator.source
        s["twin"] = self.twin.snapshot(drift=d.__dict__, budget_left=SETTINGS.repair_budget)
        return s
