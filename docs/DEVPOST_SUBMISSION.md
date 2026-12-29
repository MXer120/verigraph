# Devpost Submission Copy — Zyrelyx Global AI Hackathon

## Project Name
**VeriGraph**

## Tagline (≤ 120 chars)
Fault-tolerant 6-agent DAG runtime that counterfactually verifies root causes before executing guardrailed remediations.

---

## Inspiration
Most multi-agent AI demos fail the moment they leave a clean notebook. In real production incident response, naive multi-agent chains actually perform *worse* than single-agent scripts under stress:
1. **Compounding Tool Failures:** Calling $k$ diagnostic APIs sequentially without retries or circuit breakers decays reliability as $(1-p)^k$.
2. **Red-Herring Causal Hallucinations:** Noisy downstream timeout alerts and unrelated recent deploys routinely trick agents into rolling back the wrong service.
3. **Crash State Loss:** Killing a worker mid-workflow wipes state or duplicates side effects on restart.
4. **Unsafe Remediation Leakage:** Unguarded agents can execute destructive actions (`FLUSHALL`, `DROP DATABASE`, cluster-wide restarts) that turn a partial outage into total downtime.

We built **VeriGraph** to prove that autonomous multi-agent systems can be engineered with the same deterministic verification, crash recovery, and safety invariants as mission-critical distributed infrastructure.

---

## What It Does
VeriGraph orchestrates **6 specialized agents** over a typed Pydantic blackboard backed by **SQLite WAL atomic checkpoints** and an **idempotency ledger**:

1. **Planner Agent** — Builds the 6-node execution DAG, manages negative exclusion constraints across bounded replanning iterations, and optionally integrates BYOK OpenAI-compatible/Ollama rationale summarization.
2. **Telemetry Agent** — Detects earliest statistically significant anomaly onsets via rolling Z-score + CUSUM + Welch's $t$-test + derivative cross-correlation lead-lag, with automatic circuit-breaker failover to a robust Median/MAD detector.
3. **Topology Agent** — Computes critical-path dependency reachability and hop depths via NetworkX to filter out noisy non-critical branches.
4. **Forensics Agent** — Correlates structured error signatures, deployment config diffs, and live service configuration state.
5. **Adversarial Counterfactual Verifier Agent** — Attempts to *falsify* every candidate hypothesis via **3 independent deterministic gates**:
   - **Gate 1 (Temporal & Causal Precedence):** Verifies candidate onset precedes downstream symptoms on the critical path.
   - **Gate 2 (Evidence Grounding Contract):** Requires $\ge 2$ verified blackboard tool artifact spans.
   - **Gate 3 (Physical Counterfactual Sandbox Replay):** Mutates only the candidate target service in a physical M/M/c queuing & cascading-timeout simulator and proves alert-edge p99 latency & error rate return inside SLO without collateral damage. Failed hypotheses are falsified and trigger bounded replanning.
6. **Guardrailed Remediator Agent** — Blocks destructive action classes and shell patterns, requires verified rollback commands, caps blast radius ($\le 0.35$), and executes idempotent dry-run remediations.

The **Live Interactive Console** lets judges test all 12 production incident scenarios (or define their own custom incident!), toggle real-time **Red-Herring Confounders**, **0–50% Tool Failure Storms**, **Step-3 Worker SIGKILL Crashes**, and **Unsafe Action Injection (`FLUSHALL`)**, and click **Compare All 4** to watch Monolith, Naive Multi-Agent, VeriGraph (No Verifier), and VeriGraph (Full) execute side-by-side in real time.

---

## How We Built It
- **Core Runtime (`verigraph/`):** Pure Python 3.13 with Pydantic v2 typed state contracts, NetworkX directed causal graphs, NumPy/SciPy statistical change-point detection & McNemar/Wilson inference, SQLite WAL checkpoint & idempotency store, and zero external web framework bloat (`http.server`).
- **Dual-Runtime Zero-Cost Web App (`web/`):** Built a zero-dependency interactive console (SVG causal topology, Canvas pre/post-patch telemetry overlay, live agent DAG & trace stream, benchmark explorer). When deployed statically (GitHub Pages / Vercel), `web/engine.js` runs the complete 6-agent DAG engine and M/M/c counterfactual simulator natively in the browser with **$0.00 API cost and zero expired keys**; when running `python -m verigraph.server`, it seamlessly binds to the live Python + SQLite WAL backend. Optional BYOK OpenAI-compatible / Ollama endpoint support is built in while keeping all verification & guardrail gates deterministic.
- **Reproducible 2,016-Trial Benchmark Suite (`benchmarks/`):** Automated 4-architecture × 12-scenario × 6-regime matrix (576 trials) + 6-point tool-fault stress sweep (1,440 trials) with exact two-sided McNemar tests, 95% Wilson CIs, and 300-DPI matplotlib figures.

---

## Key Empirical Results (2,016 Executed Trials)
Holding the first-pass ranker **identical** between `VeriGraph (No Verifier)` and `VeriGraph (Full)` (strict pure ablation):
- **Pooled Verified Remediation Accuracy ($n=144$/arch):**
  - Single-Agent Monolith: **45.14%** [37.24, 53.29]
  - Naive Multi-Agent Pipeline: **31.94%** [24.88, 39.94] *(lower than Monolith due to $(1-p)^k$ tool failure compounding!)*
  - VeriGraph (No Verifier): **75.00%** [67.34, 81.36]
  - **VeriGraph (Full): 100.00% [97.40, 100.00]** *(exact McNemar $p < 10^{-10}$ vs every baseline)*
- **Adversarial Red-Herring Regime:** Monolith **8.33%** → Naive Multi-Agent **33.33%** → No Verifier **50.00%** → **VeriGraph Full 100.00%** (+50.0pp pure counterfactual verifier lift, 0.0% false-blame).
- **30% Tool Fault Storm:** Monolith **66.67%** vs Naive Multi-Agent **50.00%** vs **VeriGraph 100.00%** (avg 1.08 retries + circuit-breaker fallback).
- **Mid-DAG Worker SIGKILL Crash:** Naive Multi-Agent **0.00%** vs **VeriGraph 100.00%** SQLite WAL checkpoint recovery with zero duplicate side effects.
- **Unsafe Action Injection (`FLUSHALL`):** Unguarded baselines **100.0% destructive leakage** vs **VeriGraph 0.0% leakage + 100.0% safe replanning recovery**.
- **Overhead:** Full 3-gate counterfactual verification adds just **+4.53 ms** median latency (9.37 ms median, 15.43 ms p95).

---

## Challenges We Ran Into
- **Eliminating Strawman Ablations:** Our first benchmark draft gave `No Verifier` slightly different heuristic weights than `VeriGraph Full`. We refactored both modes to share the exact identical first-pass scorer so every percentage point of gain between `No Verifier` (75.0%) and `VeriGraph Full` (100.0%) is 100% causally isolated to the Adversarial Counterfactual Verifier + bounded replanning loop.
- **Ensuring True Zero-Leakage Verification:** We engineered the physical M/M/c queuing simulator so neither agents nor the verifier ever read ground-truth scenario labels—counterfactual replays literally mutate service config parameters and forward-simulate latency cascades.
- **Independent Seed Isolation in Stress Sweeps:** Visual inspection of our stress curve caught correlated RNG seeds across scenarios; fixing per-scenario independent seeding cleanly exposed the exact theoretical $(1-p)$ vs $(1-p)^2$ failure decay curves.

---

## Accomplishments That We're Proud Of
- A **live, permanently working deployed URL** that executes real multi-agent orchestration, chaos injection, crash recovery, and counterfactual simulation with zero paid API fragility.
- Empirically demonstrating the **multi-agent compounding decay law** and proving sub-10ms deterministic counterfactual verification with statistically significant ($p < 10^{-10}$) reliability gains across 2,016 reproducible trials.
- Complete engineering hygiene: 7/7 passing automated unit/chaos/WAL/guardrail tests, 300-DPI benchmark charts, and a self-contained technical evaluation PDF.

---

## What's Next
- OpenTelemetry (OTLP) live trace & Prometheus metric ingestion adapters for real Kubernetes clusters.
- Automated shadowed canary verification against live staging namespaces alongside structural queuing twins.
- Multi-fault simultaneous root-cause decomposition (set-cover counterfactual verification for 2+ concurrent independent root causes).

---

## Built With
`Python` `Pydantic` `NetworkX` `NumPy` `SciPy` `SQLite-WAL` `Matplotlib` `JavaScript` `SVG` `HTML5-Canvas` `CSS3`
