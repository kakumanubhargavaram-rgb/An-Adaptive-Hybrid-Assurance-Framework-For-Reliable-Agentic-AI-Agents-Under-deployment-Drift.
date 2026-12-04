"""Token and cost telemetry."""

from __future__ import annotations

from dataclasses import dataclass, field

# USD per 1M tokens (approx official pricing)
PRICING = {
    "gpt-4o": {"input": 2.50, "output": 10.00},
    "groq": {"input": 0.05, "output": 0.08},
    "local": {"input": 0.0, "output": 0.0},
}


@dataclass
class TelemetryStore:
    total_calls: int = 0
    local_calls: int = 0
    cloud_calls: int = 0
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    actual_cost_usd: float = 0.0
    baseline_cost_usd: float = 0.0
    history: list[dict] = field(default_factory=list)

    def record(
        self,
        model: str,
        input_tokens: int,
        output_tokens: int,
        is_local: bool,
    ) -> float:
        self.total_calls += 1
        if is_local:
            self.local_calls += 1
        else:
            self.cloud_calls += 1
        self.total_input_tokens += input_tokens
        self.total_output_tokens += output_tokens

        actual = _cost(model, input_tokens, output_tokens)
        baseline = _cost("gpt-4o", input_tokens, output_tokens)
        self.actual_cost_usd = round(self.actual_cost_usd + actual, 6)
        self.baseline_cost_usd = round(self.baseline_cost_usd + baseline, 6)
        self.history.append(
            {
                "model": model,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cost_usd": actual,
            }
        )
        return actual

    def gpt4o_baseline(self, input_tokens: int, output_tokens: int) -> float:
        return round(_cost("gpt-4o", input_tokens, output_tokens), 6)

    def summary(self) -> dict:
        saved = max(0.0, self.baseline_cost_usd - self.actual_cost_usd)
        local_ratio = (self.local_calls / self.total_calls * 100) if self.total_calls else 100.0
        return {
            "total_calls": self.total_calls,
            "local_calls": self.local_calls,
            "cloud_calls": self.cloud_calls,
            "total_input_tokens": self.total_input_tokens,
            "total_output_tokens": self.total_output_tokens,
            "actual_cost_usd": round(self.actual_cost_usd, 6),
            "baseline_cost_usd": round(self.baseline_cost_usd, 6),
            "cost_saved_usd": round(saved, 6),
            "local_ratio_pct": round(local_ratio, 2),
            "cost_reduction_pct": round((saved / self.baseline_cost_usd * 100) if self.baseline_cost_usd else 0, 2),
        }


def gpt4o_baseline(input_tokens: int, output_tokens: int) -> float:
    return round(_cost("gpt-4o", input_tokens, output_tokens), 6)


def _cost(model: str, input_tokens: int, output_tokens: int) -> float:
    lower = model.lower()
    if "gpt" in lower:
        rates = PRICING["gpt-4o"]
    elif "llama" in lower or "groq" in lower:
        rates = PRICING["groq"]
    else:
        rates = PRICING["local"]
    return round(
        (input_tokens / 1_000_000) * rates["input"] + (output_tokens / 1_000_000) * rates["output"],
        6,
    )
