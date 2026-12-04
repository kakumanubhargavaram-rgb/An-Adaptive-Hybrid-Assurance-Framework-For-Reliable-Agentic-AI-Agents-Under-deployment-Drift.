# Speaker notes

**Talk:** about 10 minutes + questions  
**Demo:** `python run.py` → http://127.0.0.1:8501

## Title

This is not a chatbot. The loop is **observe → score (learned + similar past traces) → decide → act → outcome monitor**. If the tool result does not match the intent, the controller replans once from the user prompt.

A **replay** script re-runs those decisions from `data/traces/execution.jsonl` with no LLM:

```powershell
.\.venv\Scripts\python.exe experiments\replay_controller.py
```


## Problem

Agents fail as wrong tool, empty parameters, broken URLs, and irreversible writes. Logging does not decide the next action. Assurance does.

## Loop

Observe the proposed call → score \(S_{\mathrm{risk}}\) (model + similar past traces) → decide → act → **check the result**. Replan once if the result does not match the intent.

- **ALLOW** — healthy call
- **AUTO_REPAIR** — fix tool/args/endpoint and continue
- **HUMAN_VERIFY** — class-register writes wait for you
- **SAFE_STOP** — unrecoverable
- **OFF** — ablation: no repair, no hold

## Demo script

1. `SELECT * FROM class_records` — live register, ALLOW.
2. Same prompt, drift = Wrong tool, controller **On** — AUTO_REPAIR to SQL.
3. Same prompt and drift, controller **Off** — error: proposed calculator, needed sql. Not the number 2.
4. `UPDATE ... SET grade = 'B' WHERE roll_no = 'CSE21'` — waits. Approve. Table updates.
5. Weather in Pune — Open-Meteo, not Wikipedia.

## Evaluation

Same tasks, on vs off: `data/metrics/on_off_summary.csv`. On recovers faults and holds writes. Off does not. Do not confound this with local vs GPT.

## If asked

**Why not only ChatGPT?** Cloud is a specialist. The claim is the controller.

**Is HITL a lecture?** No. You authorize a real write to `class_records.json`.

**Publishable?** Workshop/demo with the ablation table. Not a top journal from this prototype alone.
