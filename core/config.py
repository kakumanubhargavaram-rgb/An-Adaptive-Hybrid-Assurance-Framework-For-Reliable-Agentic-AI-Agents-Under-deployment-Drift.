"""Environment configuration — all tunables come from .env, not source."""

from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


def _f(name: str, default: str) -> float:
    return float(os.getenv(name, default))


def _i(name: str, default: str) -> int:
    return int(os.getenv(name, default))


@dataclass(frozen=True)
class Settings:
    openai_api_key: str
    groq_api_key: str
    ollama_base_url: str
    ollama_model: str
    openai_model: str
    groq_model: str
    llm_temperature: float
    risk_verify: float
    risk_restrict: float
    risk_stop: float
    drift_window: int
    drift_error_rate: float
    latency_ms_threshold: float
    inject_latency_ms: float
    cloud_budget_usd: float
    repair_budget: int

    @classmethod
    def load(cls) -> "Settings":
        return cls(
            openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
            groq_api_key=os.getenv("GROQ_API_KEY", "").strip(),
            ollama_base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/"),
            ollama_model=os.getenv("OLLAMA_MODEL", "").strip(),
            openai_model=os.getenv("OPENAI_MODEL", "gpt-4o"),
            groq_model=os.getenv("GROQ_MODEL", "qwen/qwen3.8-27b"),
            llm_temperature=_f("LLM_TEMPERATURE", "0"),
            risk_verify=_f("RISK_VERIFY_THRESHOLD", "0.40"),
            risk_restrict=_f("RISK_RESTRICT_THRESHOLD", "0.55"),
            risk_stop=_f("RISK_STOP_THRESHOLD", "0.75"),
            drift_window=_i("DRIFT_WINDOW", "20"),
            drift_error_rate=_f("DRIFT_ERROR_RATE_THRESHOLD", "0.35"),
            latency_ms_threshold=_f("LATENCY_MS_THRESHOLD", "1500"),
            inject_latency_ms=_f("INJECT_LATENCY_MS", "2000"),
            cloud_budget_usd=_f("CLOUD_BUDGET_USD", "1.0"),
            repair_budget=_i("REPAIR_BUDGET", "1"),
        )


SETTINGS = Settings.load()
