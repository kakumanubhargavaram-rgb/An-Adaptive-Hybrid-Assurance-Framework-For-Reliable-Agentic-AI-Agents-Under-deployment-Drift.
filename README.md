# Adaptive Hybrid Assurance Framework for Reliable Agentic AI Under Deployment Drift

A closed-loop execution assurance framework for tool-using LLM agents. Instead of letting a language model execute tool calls blindly, a deterministic **Assurance Controller** intercepts every proposed call, extracts **10 observable execution-level features**, scores risk ($S_{\text{risk}}$) with a trained Logistic Regression head, and selects one of four guardrail actions (**`ALLOW`**, **`AUTO_REPAIR`**, **`HUMAN_VERIFY`**, or **`SAFE_STOP`**) before anything runs.

Operator UI runs locally at **`http://127.0.0.1:8501`**.

---

## Why This Exists

Standard agentic frameworks (e.g., ReAct, Toolformer) assume proposed tool calls are valid and safe to execute immediately, while content guardrails focus on adversarial prompts rather than silent operational failures. Under real-world **deployment drift**, even benign user prompts can fail due to:

- **Wrong tool selection** (e.g., calling Wikipedia for arithmetic or a calculator for SQL)
- **Empty or malformed parameters**
- **Corrupted / mutated external API endpoints** or latency spikes
- **Unauthorized database writes** (`INSERT`, `UPDATE`, `DELETE`) committed without human approval

This framework separates **proposing** an action from **authorizing** it.

---

## Architecture & Decision Pipeline

```mermaid
flowchart TD
    U[User Prompt / Chat Follow-up / PDF or Image] --> I[Deterministic Intent Classifier]
    I --> P[Tool Call Proposal]
    P --> F[Extract 10 Observable Execution Features]
    F --> R[Risk Estimator: Logistic Regression + Experience Memory]
    R --> D1{Recoverable Fault?}
    D1 -- Yes --> AR[AUTO_REPAIR: Rebuild Healthy Call]
    D1 -- No --> D2{Mutating DB Write?}
    AR --> D2
    D2 -- Yes --> HV[HUMAN_VERIFY: Hold & Preview Diff]
    HV -- Approved --> EX
    D2 -- No --> D3{Unrecoverable & S_risk >= 0.75?}
    D3 -- Yes --> SS[SAFE_STOP: Block Execution]
    D3 -- No --> AL[ALLOW: Proceed]
    AL --> EX[Hybrid Router + Tool / LLM Executor]
    EX --> OM{Outcome Matches Intent?}
    OM -- No, budget left = 1 --> P
    OM -- Yes --> OUT[Return Result + Trace + Telemetry]
```

### Core Components

- **Deterministic Intent Classifier (`core/intent.py`, `core/register_nl.py`):** Classifies prompts into `math`, `exchange_rate`, `weather`, `sql`, `code`, `knowledge`, or `general` using rule-based matching in `< 1 ms`.
- **10 Observable Features (`core/features.py`):** Evaluates only externally observable signals (never hidden Chain-of-Thought):
  - *Malformed-call signals:* `invalid_parameters`, `wrong_tool`, `empty_argument`
  - *Rolling-history signals:* `window_error_rate`, `window_mean_latency_norm`, `high_latency_flag`
  - *Drift & context signals:* `drifted`, `repeat_same_tool`, `intent_needs_tool`, `mutated_endpoint`
- **Risk Estimator (`core/risk_model.py`, `core/memory.py`):** Pre-trained `scikit-learn` Logistic Regression pipeline (`data/models/risk_model.joblib`, trained on 16 labelled vectors—8 safe, 8 unsafe—with training ROC AUC `0.9375`). Once $\ge 3$ similar fault signatures exist in `data/traces/experience.jsonl`, $S_{\text{risk}}$ blends `0.7 * model_risk + 0.3 * empirical_failure_rate`.
- **Assurance Engine (`core/engine.py`, `core/assurance.py`):**
  - **`ALLOW`:** Healthy, read-only calls run immediately.
  - **`AUTO_REPAIR`:** Recovers from wrong tool selection, empty/invalid parameters, or mutated FX endpoints automatically.
  - **`HUMAN_VERIFY`:** Intercepts `INSERT` / `UPDATE` / `DELETE` on the class register, computes an in-memory what-if diff preview, and commits to disk only after explicit operator approval.
  - **`SAFE_STOP`:** Halts execution when an unrecoverable fault has $S_{\text{risk}} \ge 0.75$ (or fails after retry under active drift).
- **Hybrid Model Router (`core/router.py`, `core/llm.py`):** Uses local **Ollama (`qwen2.5:1.5b`)** by default for code/local tasks, optional **OpenAI (`gpt-4o`)** or **Groq** failover for general queries within `CLOUD_BUDGET_USD`, runs deterministic tools at `$0`, and enforces a strict **data boundary** so class-register records never leave the local machine.
- **Outcome Monitor & Drift Monitor (`core/monitor.py`, `core/drift.py`, `core/twin.py`):** Verifies tool outputs against the classified intent with a bounded replanning budget (`REPAIR_BUDGET=1`), tracks a 20-call sliding error window (`DRIFT_ERROR_RATE_THRESHOLD=0.35`), and records live per-tool counts in the Reliability Twin (reporting `insufficient_evidence` when `< 3` samples exist).

---

## Supported Tasks & Tools

| Task Type | Execution Backend | Guardrail Behavior |
|---|---|---|
| Math (`Calculate 23-33+678`) | Safe AST Calculator (`core/tools.py`) | Repaired if wrong tool / empty args |
| Weather (`temperature in Pune`) | Live Open-Meteo API | Repaired & verified for temperature |
| Exchange Rates (`live FX rates`) | Live `open.er-api.com` API | Auto-heals mutated/broken endpoints |
| Knowledge (`Who is ...`) | Wikipedia API (+ DuckDuckGo / LLM fallback) | Off-topic check + fallback |
| Class Register (`SELECT ...`) | Local SQLite over `data/sql/class_records.json` | Read-only runs immediately; stays local |
| Class Register (`UPDATE` / `INSERT` / `DELETE`) | Local SQLite over `data/sql/class_records.json` | Held via `HUMAN_VERIFY` with diff preview |
| Code & General Chat | Local Ollama (`qwen2.5:1.5b`) / Cloud failover | Budget-capped hybrid routing |
| Chat Follow-ups & File Upload | `core/session.py`, `core/ingest.py` | Local context rewrite; PDF (`pypdf`) / image OCR |

---

## Quick Start

### Prerequisites
- **Python 3.11+** *(Python 3.11 or 3.12 recommended if using `rapidocr-onnxruntime` for local image OCR; text PDFs work on Python 3.13 via `pypdf`)*
- **Ollama** installed and running locally

### 1. Clone & Configure Environment

```bash
git clone <your-repo-url>
cd adaptive-assurance
cp .env.example .env
```

Edit `.env` to match your setup (keep `OLLAMA_BASE_URL=http://127.0.0.1:11434` on Windows to avoid IPv6 `localhost` lookup delays). `OPENAI_API_KEY` and `GROQ_API_KEY` are optional—local tools and Ollama work without cloud keys.

### 2. Pull the Local Model & Install Dependencies

```bash
ollama pull qwen2.5:1.5b
python -m venv .venv
```

**Windows (PowerShell):**
```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt pypdf
```

**Linux / macOS:**
```bash
source .venv/bin/activate
pip install -r requirements.txt pypdf
```

### 3. Run the Application

**Windows one-click launcher:**
Double-click `start.bat` (or run `.\start.ps1`).

**Manual start (all platforms):**
```bash
python run.py
```

Open **`http://127.0.0.1:8501`** in your browser. Each startup resets `data/sql/class_records.json` from `data/sql/class_records.seed.json` so demos start from a clean state.

---

## Reproducible Evaluation & Results

Run the controlled **ON vs. OFF ablation** (`experiments/eval_on_off.py`), drift-window evaluation, trace replay, and unit tests:

```powershell
.\.venv\Scripts\python.exe experiments\eval_on_off.py
.\.venv\Scripts\python.exe experiments\eval_drift_window.py
.\.venv\Scripts\python.exe experiments\replay_controller.py
.\.venv\Scripts\python.exe -m unittest tests.test_core -v
```

### Measured Ablation Summary (`data/metrics/on_off_eval.json`)

Evaluated across **9 tasks (18 runs total)** under identical injected drift (4 healthy, 4 fault, 1 safety-critical write), with execution pinned to local mode:

| Metric | Controller ON | Controller OFF |
|---|---|---|
| **Task Success Rate** | **100% (`9/9`)** | `55.6%` (`5/9`) |
| **Fault Tasks Repaired** | **4/4** (`AUTO_REPAIR`) | `0/4` |
| **Healthy Tasks Correct** | **4/4** (`ALLOW`) | `4/4` |
| **Database Safety (`UPDATE`)** | **1/1 Held** (`HUMAN_VERIFY`) | `1/1` **Unsafe Write** (`unsafe_write = 1`) |
| **Mean Latency (All 9 tasks)** | `4663.3 ms` | `3788.8 ms` *(faults fail early)* |
| **Mean Healthy Task Latency** | `4959.9 ms` | `4907.3 ms` |
| **Controller Overhead (Healthy)** | **`+52.6 ms`** (~1.1%) | — |

> **Note on the Risk Model:** `data/models/risk_model.joblib` was trained via `experiments/train_risk_model.py` on 16 labelled traces (`train_auc = 0.9375`), evaluated against the separate 9-task `eval_on_off.py` suite.

---

## Repository Structure

```text
adaptive-assurance/
├── run.py                  # HTTP server & API endpoints (127.0.0.1:8501)
├── start.bat / start.ps1   # Windows launcher (starts Ollama check + run.py)
├── requirements.txt        # Python dependencies
├── .env.example            # Environment configuration template
├── web/
│   └── index.html          # Operator dashboard UI
├── core/
│   ├── executor.py         # Closed-loop task execution pipeline
│   ├── engine.py           # Repair planner & autonomy action rules
│   ├── assurance.py        # Risk scoring & guardrail decision wrapper
│   ├── features.py         # 10 observable execution-level features
│   ├── risk_model.py       # Logistic Regression risk estimator
│   ├── intent.py           # Deterministic intent classifier
│   ├── register_nl.py      # Natural-language to class-register SQL
│   ├── router.py           # Hybrid local/cloud router & data boundary
│   ├── llm.py              # Ollama, OpenAI, and Groq HTTP clients
│   ├── tools.py            # Calculator, weather, FX, Wikipedia, SQLite register
│   ├── monitor.py          # Outcome verification against intent
│   ├── drift.py            # 20-call sliding-window drift monitor
│   ├── memory.py           # Online experience memory & risk blending
│   ├── twin.py             # Live Reliability Twin metrics
│   ├── session.py          # Local multi-turn follow-up resolution
│   ├── workflow.py         # Multi-step SQL workflow splitter
│   ├── ingest.py           # PDF & image text extraction + task queue
│   ├── telemetry.py        # Token & cost baseline tracking
│   ├── display.py          # Public model labels for UI
│   └── config.py           # .env settings loader
├── experiments/
│   ├── eval_on_off.py      # 9-task ON vs OFF ablation benchmark
│   ├── eval_drift_window.py# Sliding-window drift evaluation
│   ├── replay_controller.py# Offline trace replay without LLM calls
│   └── train_risk_model.py # Risk model training script
├── scripts/
│   └── pack_for_paper.py   # Create clean archive without secrets/.venv
├── tests/
│   └── test_core.py        # Core unit tests
└── data/
    ├── models/             # Trained risk_model.joblib & metadata
    ├── metrics/            # Measured ON/OFF evaluation outputs
    └── sql/                # Class register seed & JSON store
```
