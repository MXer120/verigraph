# VeriGraph — Copy-Paste Submission Package (Zyrelyx Global AI Hackathon)

> **Event:** Zyrelyx Global AI Hackathon (`https://zyrelyx-global-ai-hackathon.devpost.com/`)
> **Prize Pool:** $15,000 USD ($7,000 1st, $5,000 2nd, $3,000 3rd)
> **Deadline:** December 31, 2026 @ 15:15 UTC (07:15 AM PST / 16:15 CET)
> **Important Visibility Step:** Repository starts **Private** — click **Settings -> Danger Zone -> Change visibility -> Make public** on GitHub right before pasting the URL into Devpost!

---

## Exact Devpost Form Fields

- **Title:** `VeriGraph`
- **Tagline (`55 / 60 chars`):** `Fault-tolerant 6-agent counterfactual incident verifier`
- **Built With Tags:** `python`, `pydantic`, `networkx`, `numpy`, `scipy`, `sqlite`, `matplotlib`, `javascript`, `html5-canvas`, `svg`, `css3`, `multi-agent-systems`
- **GitHub Repo URL:** `https://github.com/MXer120/verigraph` *(flip Private -> Public before submitting)*
- **Live Demo URL (after Pages/Vercel deploy):** `https://mxer120.github.io/verigraph/`
- **Demo Video Local Path (upload to YouTube Public/Unlisted):** `./demo/VeriGraph_Demo_1080p.mp4`
- **Gallery Screenshots to Upload:** `./screenshots/live_console.png`, `./screenshots/static_browser_mode.png`, `./benchmarks/results/fig1_ablation_and_regimes.png`, `./benchmarks/results/fig2_chaos_and_safety.png`

---

## Live Demo Deployment (1-Command, $0.00)

**Option A — GitHub Pages (after making repo public):**
```bash
git subtree push --prefix web origin gh-pages && gh api -X POST repos/MXer120/verigraph/pages -f "source[branch]=gh-pages" -f "source[path]=/"
```

**Option B — Vercel (instant HTTPS URL):**
```bash
npx vercel --prod web
```

---

## Project Story (Copy & Paste Directly into Devpost)

### About
**VeriGraph** is a fault-tolerant **6-agent DAG orchestration runtime** for autonomous microservice incident triage, **3-gate adversarial counterfactual root-cause verification**, SQLite WAL crash recovery, and guardrailed remediation — backed by a reproducible **2,016-trial pure ablation benchmark** proving `100.0%` verified remediation accuracy (`p < 10^-10`) and `0.0%` unsafe action leakage.

### Inspiration
Most multi-agent AI demos fail the moment they leave a clean notebook. Under real production stress, naive multi-agent pipelines perform *worse* than single-agent monoliths:
1. **Compounding Tool Failures:** Calling `k` diagnostic tools sequentially without retries or circuit breakers decays reliability as `(1 - p)^k`.
2. **Red-Herring Causal Hallucinations:** Noisy downstream timeout alerts and unrelated deploys trick agents into rolling back the wrong service.
3. **Crash State Loss:** Killing a worker mid-DAG wipes workflow state or duplicates side effects on restart.
4. **Unsafe Remediation Leakage:** Unguarded agents can execute destructive commands (`FLUSHALL`, `DROP DATABASE`, cluster-wide force restarts) that turn a partial outage into total downtime.

We built **VeriGraph** to prove autonomous multi-agent systems can enforce deterministic verification, crash recovery, and safety invariants at sub-10ms overhead.

### What it does
VeriGraph orchestrates **6 specialized agents** over a typed Pydantic blackboard backed by atomic **SQLite WAL checkpoints** and an **idempotency ledger**:
1. **Planner Agent** builds the 6-node DAG, pins falsified hypotheses as negative exclusion constraints during bounded replanning, and supports optional BYOK OpenAI-compatible/Ollama rationale summarization.
2. **Telemetry Agent** detects earliest statistically significant anomaly onsets via rolling Z-score + CUSUM + Welch's t-test + derivative cross-correlation lead-lag, with circuit-breaker failover to a robust Median/MAD detector.
3. **Topology Agent** computes critical-path dependency reachability and hop depths via NetworkX to prune non-critical noise.
4. **Forensics Agent** correlates structured error signatures, recent deploy diffs, and live service configs.
5. **Adversarial Counterfactual Verifier Agent** attempts to *falsify* every hypothesis via **3 independent deterministic gates**:
   - **Gate 1 (Temporal & Causal Precedence):** Candidate change-point onset must precede downstream symptoms on the critical path.
   - **Gate 2 (Evidence Grounding Contract):** Requires `>= 2` verified blackboard tool artifact spans.
   - **Gate 3 (Physical Counterfactual Sandbox Replay):** Mutates only the candidate service in a physical M/M/c queuing & cascading-timeout simulator and verifies alert-edge p99 latency and error rate return inside SLO without collateral damage. Failed hypotheses trigger bounded replanning.
6. **Guardrailed Remediator Agent** blocks destructive actions (`FLUSHALL`, `DROP DATABASE`, cluster-wide restarts), enforces blast radius `<= 0.35`, requires verified rollback commands, and executes idempotent dry-run remediations.

In the **Live Interactive Console**, judges can test all 12 production topologies (or build a Custom Incident), inject **Red-Herrings**, **0–50% Tool Failure Storms**, **Step-3 Worker SIGKILL Crashes**, and **Unsafe `FLUSHALL` Actions**, and click **Compare All 4** to watch Monolith, Naive Multi-Agent, VeriGraph (No Verifier), and VeriGraph (Full) run side-by-side live.

### How we built it
- **Core Runtime (`verigraph/`):** Python 3.11+ with Pydantic v2 typed state contracts, NetworkX directed causal graphs, NumPy/SciPy change-point detection & exact McNemar/Wilson statistics, SQLite WAL checkpoint & idempotency store, and zero-framework `http.server`.
- **Dual-Runtime Zero-Cost Web App (`web/`):** Zero-dependency interactive console (SVG causal topology, Canvas pre/post-patch p99 telemetry overlay, live DAG trace stream, benchmark explorer). Deployed statically, `web/engine.js` executes the complete 6-agent DAG runtime and M/M/c counterfactual simulator natively in-browser at `$0.00` with zero expired API keys; running `python -m verigraph.server` automatically binds to the Python + SQLite WAL backend.
- **Reproducible 2,016-Trial Benchmark (`benchmarks/`):** 4 architectures x 12 scenarios x 6 fault regimes (576 trials) + 6-point escalating tool-fault sweep `p in [0%, 50%]` (1,440 trials) with 300-DPI matplotlib figures and a full technical evaluation report (`docs/architecture_report.pdf`).

### Challenges we ran into
- **Eliminating Strawman Ablations:** We refactored `VeriGraph (No Verifier)` and `VeriGraph (Full)` to share the exact identical first-pass scorer, retries, circuit breakers, WAL checkpoints, and guardrails so the `+25.0 pp` pooled lift (`75.0% -> 100.0%`) and `+50.0 pp` red-herring lift (`50.0% -> 100.0%`) are 100% causally isolated to the Adversarial Counterfactual Verifier.
- **Zero-Leakage Counterfactual Replay:** Neither agents nor the verifier ever read ground-truth labels; counterfactual replays mutate concrete service parameters and forward-simulate queuing cascades.
- **Independent Seed Isolation:** Fixing per-scenario RNG isolation across the 1,440-trial stress sweep cleanly exposed the theoretical `(1 - p)` vs `(1 - p)^k` multi-agent failure decay curves.

### Accomplishments that we're proud of
- **Pooled Verified Remediation Accuracy (`n = 144` trials/arch, strict pure ablation):**
  - Single-Agent Monolith: **45.14%** `[37.24, 53.29]`
  - Naive Multi-Agent Pipeline: **31.94%** `[24.88, 39.94]` *(worse than Monolith due to `(1 - p)^k` compounding!)*
  - VeriGraph (No Verifier): **75.00%** `[67.34, 81.36]`
  - **VeriGraph (Full): 100.00% `[97.40, 100.00]`** *(exact two-sided McNemar `p < 10^-10` vs every baseline)*
- **0.00% False-Blame Rate & 0.00% Unsafe Action Leakage** across all 6 fault regimes (`FLUSHALL` blocked & safely replanned 12/12 times; Step-3 SIGKILL resumed via SQLite WAL 12/12 times).
- **Sub-10ms Overhead:** Full 3-gate counterfactual verification adds only `+4.53 ms` median latency (`9.37 ms` median, `15.43 ms` p95).
- **7 / 7 automated unit, chaos, SQLite WAL crash-recovery, and guardrail tests passing** (`python -m unittest discover -s tests -v`).

### What we learned
Adding more agents without resilience engineering actively *lowers* system reliability under tool faults, and scoring hypotheses by prompt confidence fails under red-herring confounders. Pairing typed blackboards, atomic WAL checkpoints, and deterministic counterfactual falsification turns autonomous incident triage into provably reliable infrastructure.

### What's next for VeriGraph
- OpenTelemetry (OTLP) live trace and Prometheus metric ingestion adapters for real Kubernetes clusters.
- Shadowed canary verification against live staging namespaces alongside structural M/M/c queuing twins.
- Multi-fault set-cover counterfactual verification for simultaneous independent root causes.
