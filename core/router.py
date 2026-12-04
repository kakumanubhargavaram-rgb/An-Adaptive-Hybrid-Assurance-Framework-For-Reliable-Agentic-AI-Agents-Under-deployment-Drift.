"""Hybrid model router driven by intent, risk, budget, and live backend availability."""

from __future__ import annotations

from dataclasses import dataclass, field

from core.config import SETTINGS
from core.intent import Intent


@dataclass
class RouteDecision:
    model: str
    is_local: bool
    provider: str
    reason: str
    reasons: list[str] = field(default_factory=list)


class HybridRouter:
    def __init__(self, local_model_resolver=None) -> None:
        self._resolve_local = local_model_resolver

    def route(
        self,
        intent: Intent,
        preference: str,
        risk_score: float,
        cloud_spend_usd: float,
        local_available: bool,
        cloud_available: bool,
        groq_available: bool,
    ) -> RouteDecision:
        reasons: list[str] = []
        pref = preference.lower().strip()
        local_model = self._local_name()
        cloud_model = SETTINGS.openai_model if cloud_available else (
            SETTINGS.groq_model if groq_available else local_model
        )
        cloud_provider = "openai" if cloud_available else ("groq" if groq_available else "ollama")

        if pref in {"local", "qwen"}:
            reasons.append("user_selected_local")
            if not local_available:
                reasons.append("local_unavailable_escalate")
                return self._cloud(cloud_model, cloud_provider, reasons, "Local requested but Ollama is down")
            return RouteDecision(local_model, True, "ollama", "User selected local model ($0)", reasons)

        if pref in {"cloud", "gpt", "public"}:
            reasons.append("user_selected_cloud")
            if intent.type in {"sql", "math", "weather", "exchange_rate"}:
                reasons.append("cloud_ignored_live_tool_or_register")
                return RouteDecision(
                    local_model,
                    True,
                    "ollama",
                    "Cloud route does not override calculator, weather, FX, or the class register",
                    reasons,
                )
            if not (cloud_available or groq_available):
                reasons.append("cloud_unavailable_fallback_local")
                return RouteDecision(local_model, True, "ollama", "Cloud requested but no cloud key/API", reasons)
            return RouteDecision(cloud_model, False, cloud_provider, "User selected cloud model", reasons)

        if cloud_spend_usd >= SETTINGS.cloud_budget_usd and local_available:
            reasons.append(f"cloud_budget_reached_{SETTINGS.cloud_budget_usd}")
            return RouteDecision(local_model, True, "ollama", "Cloud budget cap — staying local", reasons)

        if risk_score >= SETTINGS.risk_restrict and (cloud_available or groq_available):
            if intent.type in {"code", "general"}:
                reasons.append(f"risk_{risk_score:.2f}_ge_restrict_{SETTINGS.risk_restrict}")
                return RouteDecision(cloud_model, False, cloud_provider, "Risk exceeded restrict threshold", reasons)
            reasons.append("risk_high_but_tool_task_stays_local")

        if intent.type == "code" and local_available:
            reasons.append("intent_code_prefers_local_qwen")
            return RouteDecision(local_model, True, "ollama", "Code generation — local qwen", reasons)

        if intent.type == "general" and (cloud_available or groq_available):
            reasons.append("intent_general_prefers_cloud")
            return RouteDecision(cloud_model, False, cloud_provider, "Open-ended text — cloud LLM", reasons)

        if intent.type == "code" and (cloud_available or groq_available):
            reasons.append("intent_code_local_unavailable_cloud")
            return RouteDecision(cloud_model, False, cloud_provider, "Code — Ollama down, using cloud LLM", reasons)

        if intent.type == "sql":
            reasons.append("data_boundary_class_register_local_only")
            return RouteDecision(
                local_model,
                True,
                "ollama",
                "Class register stays on this machine — never sent to a cloud model",
                reasons,
            )

        if intent.type in {"math", "exchange_rate", "knowledge", "weather"}:
            reasons.append(f"intent_{intent.type}_prefers_local_or_tools")
            if local_available or intent.type != "general":
                return RouteDecision(local_model, True, "ollama", "Routine/tool task — local route ($0)", reasons)

        if local_available:
            reasons.append("default_local")
            return RouteDecision(local_model, True, "ollama", "Default local route", reasons)

        reasons.append("no_local_use_cloud")
        return RouteDecision(cloud_model, False, cloud_provider, "Local unavailable — cloud", reasons)

    def _local_name(self) -> str:
        if self._resolve_local:
            return self._resolve_local()
        return SETTINGS.ollama_model or "qwen2.5:3b"

    def _cloud(self, model: str, provider: str, reasons: list[str], reason: str) -> RouteDecision:
        return RouteDecision(model, False, provider, reason, reasons)
