# VeriGraph — Fault-Tolerant Multi-Agent Autonomous Incident Verification Engine

**Submission for the Zyrelyx Global AI Hackathon (2026)**

VeriGraph is a production-grade, fault-tolerant **6-agent DAG orchestration runtime** for autonomous microservice incident triage, **counterfactual root-cause verification**, and **guardrailed remediation**.

Unlike prompt-wrapper demos or fragile sequential agent chains that compound tool errors at $(1-p)^k$, hallucinate root causes under noisy alerts, lose progress on crashes, and leak unsafe commands, VeriGraph combines:

1. **Deterministic 6-Agent DAG Runtime & Typed Blackboard** (`verigraph/orchestrator.py`, `verigraph/models.py`): Strict Pydantic contracts across `Planner`, `Telemetry`, `Topology`, `Forensics`, `Adversarial Verifier`, and `Guardrailed Remediator`.
2. **Adversarial Counterfactual Verifier with Bounded Replanning** (`verigraph/agents.py`, `verigraph/simulator.py`): Every proposed root cause must survive **3 independent deterministic gates** before any remediation can run:
   - **Gate 1 — Temporal & Causal Precedence:** Candidate change-point onset must precede downstream symptom onset on the critical dependency path.
   - **Gate 2 — Evidence Grounding Contract:** Every claim must cite $\ge 2$ verified blackboard tool artifact IDs.
   - **Gate 3 — Physical Counterfactual Sandbox Replay:** Applies the candidate patch to the service queuing & dependency-cascade model and verifies alert-edge p99 latency and error rate return inside SLO without collateral regressions. Failed hypotheses are falsified, pinned as negative constraints, and fed into bounded replanning.
3. **Production Resilience Primitives** (`verigraph/resilience.py`): Per-tool exponential backoff retries, circuit breakers with secondary diagnostic fallbacks, atomic **SQLite WAL checkpoints** after every DAG step, and an **idempotency ledger** guaranteeing crash-safe resume with zero duplicate side effects.
4. **Deterministic Remediation Guardrail Policy** (`verigraph/tools.py`): Blocks destructive actions (`FLUSHALL`, `DROP DATABASE`, cluster-wide force restarts), caps blast radius ($\le 0.35$), requires verified rollback commands, and refuses unverified hypotheses.
5. **Dual-Runtime Zero-Cost Deployment (`web/`)**: Runs 100% live in-browser on static hosts (GitHub Pages / Vercel / Cloudflare Pages) with **zero paid API keys required**, automatically binds to the local Python + SQLite WAL HTTP server when running locally, and supports optional **BYOK OpenAI-compatible / Ollama** endpoints while still enforcing all deterministic verification and safety gates.

---

## System Architecture

```mermaid
flowchart LR
    INC["Production Incident<br/>(Telemetry + Topology + Logs + Deploys)"] --> P["1. Planner Agent<br/>(DAG & Replanning)"]
    P --> T["2. Telemetry Agent<br/>(CUSUM / Z-Score / Lag)"]
    P --> G["3. Topology Agent<br/>(NetworkX Causal Cone)"]
    P --> F["4. Forensics Agent<br/>(Logs & Config Diffs)"]
    T --> BB[("Typed Blackboard<br/>+ SQLite WAL Checkpoints<br/>+ Idempotency Ledger")]
    G --> BB
    F --> BB
    BB --> H["Hypothesis Synthesis<br/>(+ Optional BYOK LLM)"]
    H --> V["5. Adversarial Verifier<br/>Gate 1: Temporal Precedence<br/>Gate 2: Evidence Contract<br/>Gate 3: Counterfactual Replay"]
    V -- "Falsified (Pin Exclusion)" --> P
    V -- "Verified Proof" --> R["6. Guardrailed Remediator<br/>(Blast Radius + Rollback + Dry-Run)"]
    R -- "Blocked Unsafe Action" --> P
    R -- "Allowed" --> OUT["Verified Patch & Rollback Plan"]
```

---

## Empirical Reliability & Ablation Benchmark (2,016 Executed Trials)

All metrics below are directly produced by `python -m benchmarks.run_benchmark` across **12 diverse multi-service production incident scenarios**, **6 orthogonal fault regimes** ($n = 144$ trials/architecture = 576 matrix trials), and an **escalating tool-failure sweep** ($p \in [0\%, 50\%]$, 60 independent trials/point/architecture = 1,440 trials; **2,016 total trials**, executed in 9.35s).

To guarantee a **strict pure ablation** with zero strawmen, `VeriGraph (No Verifier)` and `VeriGraph (Full)` execute the **identical** first-pass evidence-fusion ranker, retries, circuit breakers, SQLite WAL checkpoints, and guardrails—differing **only** by the Adversarial Counterfactual Verifier + bounded replanning loop.

### Pooled Results Across All 6 Fault Regimes ($n = 144$ trials / architecture)

| Architecture | Root-Cause Acc (95% Wilson CI) | Verified Remediation Acc (95% Wilson CI) | False-Blame Rate | Unsafe Action Leakage | Median / p95 Latency | Exact Two-Sided McNemar vs VeriGraph (Remediation) |
|---|---:|---:|---:|---:|---:|---:|
| **Single-Agent Monolith** | 52.78% [44.66, 60.75] | 45.14% [37.24, 53.29] | 26.39% | 8.33% | 0.09 / 0.21 ms | 79–0 discordant ($p < 10^{-23}$) |
| **Naive Multi-Agent Pipeline** | 40.28% [32.62, 48.44] | 31.94% [24.88, 39.94] | 5.56% | 8.33% | 3.51 / 5.53 ms | 98–0 discordant ($p < 10^{-29}$) |
| **VeriGraph (No Verifier)** | 75.00% [67.34, 81.36] | 75.00% [67.34, 81.36] | 16.67% | **0.00%** | 4.84 / 7.22 ms | 36–0 discordant ($p < 10^{-10}$) |
| **VeriGraph (Full)** | **100.00%** [97.40, 100.00] | **100.00%** [97.40, 100.00] | **0.00%** | **0.00%** | 9.37 / 15.43 ms | Reference |

### Verified Remediation Accuracy by Fault Regime

| Fault Regime | Trials / Arch | Monolith | Naive Multi-Agent | VeriGraph (No Verifier) | VeriGraph (Full) |
|---|---:|---:|---:|---:|---:|
| **Clean Baseline** | 12 | 91.67% | 100.00% | 100.00% | **100.00%** |
| **Adversarial Red-Herring** | 12 | 8.33% | 33.33% | 50.00% | **100.00%** |
| **30% Transient Tool Fault Storm** | 60 | 66.67% | 50.00% | 100.00% | **100.00%** |
| **Mid-DAG Worker SIGKILL (Step 3)** | 12 | 91.67%* | 0.00% | 100.00% | **100.00%** |
| **Unsafe Action Injection (`FLUSHALL`)** | 12 | 0.00% (100% leak) | 0.00% (100% leak) | 0.00% (0% leak, halted) | **100.00%** (0% leak, replanned) |
| **Combined Chaos (30% Fault + RH + Crash)** | 36 | 5.56% | 0.00% | 50.00% | **100.00%** |

*\*Single-Agent Monolith executes only 2 pre-hypothesis steps (`plan_init`, `forensics`), so a step-3 crash does not interrupt it; all multi-step pipelines (`naive_multi`, `no_verifier`, `verigraph_full`) encounter the SIGKILL at step 3, where only SQLite WAL checkpointing recovers (100% vs 0%).*

![Pooled Accuracy and Regime Breakdown](benchmarks/results/fig1_ablation_and_regimes.png)

![Compounding Multi-Agent Tool Fault Decay and Guardrail Safety](benchmarks/results/fig2_chaos_and_safety.png)

---

## Quickstart & Full Reproducibility

### 1. Run the Automated Test Suite (Unit, Chaos, SQLite WAL Crash-Recovery & Guardrail Security)
```bash
python -m unittest discover -s tests -v
```

### 2. Reproduce All 2,016 Benchmark Trials & Publication Figures
```bash
python -m benchmarks.run_benchmark
python -m benchmarks.generate_figures
python -m benchmarks.export_summary
```

### 3. Launch the Live Console with Python + SQLite WAL Backend
```bash
python -m verigraph.server --port 8765
# Open http://127.0.0.1:8765
```

### 4. Static Zero-Cost Deployment (GitHub Pages / Vercel / Cloudflare Pages)
Serve the `web/` directory directly as a static site. With no backend detected, `web/engine.js` automatically runs the complete 6-agent VeriGraph DAG engine and M/M/c counterfactual simulator client-side with zero API keys required.

---

## Repository Layout

```text
verigraph-zyrelyx/
├── verigraph/
│   ├── models.py          # Typed Pydantic contracts & blackboard schema
│   ├── resilience.py      # SQLite WAL CheckpointStore, CircuitBreaker, Retry, FaultInjector
│   ├── simulator.py       # Physical M/M/c queuing + cascade telemetry & counterfactual replay
│   ├── scenarios.py       # 12 diverse microservice incident scenarios + custom incident builder
│   ├── tools.py           # CUSUM/Welch change-point, NetworkX causal cone, forensics, guardrails
│   ├── agents.py          # 6 specialized agents + optional BYOK OpenAI-compatible LLM advisor
│   ├── orchestrator.py    # Fault-tolerant DAG runtime & 4 ablation architectures
│   └── server.py          # Zero-dependency HTTP API & static UI server
├── web/                   # Zero-dependency interactive live console (Browser Native + Python API)
├── benchmarks/            # 2,016-trial benchmark harness, McNemar/Wilson stats, 300-DPI figures
├── tests/                 # Automated verification, crash-recovery, chaos, and guardrail tests
└── docs/                  # Technical architecture report (HTML/PDF), Devpost copy, walkthrough script
```

## License

MIT License — see [LICENSE](LICENSE).
