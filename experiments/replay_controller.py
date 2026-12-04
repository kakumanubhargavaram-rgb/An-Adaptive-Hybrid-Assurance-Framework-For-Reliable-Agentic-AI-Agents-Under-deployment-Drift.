"""Replay controller decisions from traces — no LLM required.

  .\\.venv\\Scripts\\python.exe experiments\\replay_controller.py
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.engine import autonomy_action, plan_repair
from core.intent import classify_prompt

TRACE = ROOT / "data" / "traces" / "execution.jsonl"
OUT = ROOT / "data" / "metrics" / "replay_agreement.json"


def _tasks(path: Path) -> list[dict]:
    by_id: dict[str, list[dict]] = defaultdict(list)
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            tid = row.get("task_id")
            if tid:
                by_id[tid].append(row)
    packed = []
    for tid, events in by_id.items():
        prompt = next((e.get("user_input") for e in events if e.get("user_input")), "")
        obs = next((e for e in events if e.get("event") == "assurance_observe"), None)
        dec = next((e for e in events if e.get("event") == "assurance_decide"), None)
        if not prompt or not obs or not dec:
            continue
        packed.append({"task_id": tid, "prompt": prompt, "observe": obs, "decide": dec})
    return packed


def main() -> None:
    rows = _tasks(TRACE)
    agree = 0
    compared = []
    for item in rows:
        intent = classify_prompt(item["prompt"])
        features = item["observe"].get("features") or {}
        proposed = item["observe"].get("proposed_tool") or ""
        arguments = item["observe"].get("arguments") or {}
        repair = plan_repair(
            intent=intent,
            prompt=item["prompt"],
            proposed_tool=proposed,
            arguments=arguments,
            features=features,
            human_approved=False,
        )
        action, _reason = autonomy_action(
            features=features,
            risk=float(item["observe"].get("risk") or 0),
            repair=repair,
            human_approved=False,
        )
        recorded = item["decide"].get("action")
        match = action == recorded or recorded == "OFF"
        agree += int(action == recorded)
        compared.append(
            {
                "task_id": item["task_id"],
                "recorded": recorded,
                "replayed": action,
                "match": action == recorded,
                "skipped_off": recorded == "OFF",
            }
        )
    n = len(compared) or 1
    summary = {
        "n": len(compared),
        "agree": agree,
        "agreement_rate": round(agree / n, 3),
        "note": "OFF rows are a UI ablation, not a controller decision.",
        "rows": compared[-40:],
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps({k: summary[k] for k in ("n", "agree", "agreement_rate", "note")}, indent=2))
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
