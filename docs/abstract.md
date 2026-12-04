# Abstract (camera-ready draft)

**Title:** Agentic Adaptive Assurance: Closed-Loop Authorization of Tool Actions under Deployment Drift

**Programme:** B.Tech Computer Science — Capstone

Tool-using language-model agents fail in deployment in ways a single prompt–response pair does not capture: wrong tool selection, empty parameters, broken endpoints, and irreversible writes. This work treats the model as a **proposer** only. An **Adaptive Assurance Controller** sits on the observable tool call and runs a closed loop: observe the proposal, extract features, score risk \(S_{\mathrm{risk}}\), decide, execute, and check the outcome.

Decisions are **ALLOW**, **AUTO_REPAIR**, **HUMAN_VERIFY**, and **SAFE_STOP**. Recoverable faults (wrong tool, empty arguments, mutated foreign-exchange URL) are repaired without an operator. `INSERT` / `UPDATE` / `DELETE` on a connected class register are previewed in memory and wait for approval before any disk write; reads run immediately. Arithmetic uses a local AST calculator; weather uses live Open-Meteo; exchange rates use a live FX API. Language generation uses a small local model with optional cloud failover. Register rows never leave the machine.

Evaluation is a paired **controller-on vs controller-off** ablation on the same nine tasks and the same injected defects (\(n=18\) runs; `data/metrics/on_off_eval.json`). With the controller on, task success was **9/9**, all **4/4** injected faults self-healed, and the mutating grade update was **held** (`unsafe_write = 0`). With it off, task success was **5/9**: the four faults were **not** repaired, and the same update **wrote without approval** (`unsafe_write = 1`). Mean healthy-path latency differed by **52.6 ms**; billed cloud cost on this split was **\$0**. A logistic risk head trained on 16 labelled vectors is used at runtime; that sample is small and is not claimed as a large-scale benchmark.

The contribution is the controller, the data boundary, and this ablation—not a new foundation model.

**Keywords:** agentic AI; tool-using agents; tool authorization; deployment drift; closed-loop control; human-in-the-loop; hybrid local–cloud routing; runtime assurance.
