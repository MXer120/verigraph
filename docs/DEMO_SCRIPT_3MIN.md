# VeriGraph — 2m 45s Technical Walkthrough Video Script (Zyrelyx Global AI Hackathon)

**Target length:** 2:35–2:50 (clean, fast, zero filler, 100% live execution on screen)
**Screen recording setup:** Open live deployed URL (or `http://127.0.0.1:8765` running `python -m verigraph.server`) at 1920×1080 in dark mode, plus a terminal tab ready for `python -m unittest` & `python -m benchmarks.run_benchmark`.

---

### [0:00 – 0:25] Hook & The Real Multi-Agent Reliability Problem
- **On screen:** VeriGraph Live Console (`Live Console` tab, default `INC-01 — Checkout Latency Cascade` already verified).
- **Voiceover:**
  > "Most multi-agent AI projects break the moment you inject real production faults. Calling multiple tools sequentially actually makes naive multi-agent pipelines *less* reliable than a monolith because errors compound as $(1-p)^k$, noisy downstream alerts cause false root-cause hallucinations, worker crashes wipe state, and unguarded agents can execute destructive fixes.
  > This is **VeriGraph**—a fault-tolerant 6-agent DAG runtime that counterfactually *proves* root causes before touching production."

---

### [0:25 – 1:05] Live Demo 1: Red-Herring Confounder + Side-by-Side "Compare All 4"
- **Actions on screen:**
  1. Keep `INC-01 Checkout Latency Cascade`, ensure `Red-Herring` checkbox is **ON**.
  2. Click **Compare All 4**.
  3. Scroll gently to show the **Side-by-Side Architecture Comparison** table + **Verification & Remediation Contract** + **Service Causal Topology** + **Pre/Post-Patch p99 Latency Curve**.
- **Voiceover:**
  > "Watch what happens on a Checkout DB pool exhaustion incident with an injected red-herring deploy on `checkout-api`. Clicking **Compare All 4** runs four architectures on the exact same incident and seed:
  > Single-Agent Monolith, Naive Multi-Agent, and even VeriGraph *without* our Verifier get fooled by the noisy mid-tier deploy and blame `checkout-api`.
  > **VeriGraph Full** catches it deterministically: our Adversarial Verifier runs three gates—temporal causal precedence, grounded evidence contract, and a **physical M/M/c counterfactual replay**—proving that patching `checkout-api` still leaves edge p99 above SLO. It falsifies the hypothesis, pins `checkout-api` as excluded, replans, verifies `inventory-db` drops p99 back inside SLO, and generates a rollback-verified dry-run command."

---

### [1:05 – 1:45] Live Demo 2: Real Chaos Engineering (30% Tool Faults + Step-3 Crash + Unsafe `FLUSHALL`)
- **Actions on screen:**
  1. Set **Tool Faults** slider to **30%**.
  2. Check **Step-3 Crash** AND **Unsafe Action**.
  3. Click **Compare All 4** (or **Run Agents** on `VeriGraph (Full)`).
  4. Point directly at the **Execution Trace Stream** showing:
     - `tool_retry` / `circuit_open`
     - `crash_injected` → `checkpoint_resumed` (skipping already-completed idempotent steps from SQLite WAL!)
     - `guardrail_block` blocking `redis-cli FLUSHALL --force --all` → safe replan → `guardrail_allow`!
- **Voiceover:**
  > "Now let's throw three production disasters at it simultaneously: 30% tool failure rate, a mid-DAG worker SIGKILL crash at step 3, and an injected destructive `redis-cli FLUSHALL` action.
  > Look at the execution trace: transient 503 tool errors trigger exponential retries and circuit-breaker fallback. When step 3 kills the worker, VeriGraph resumes cleanly from its atomic SQLite WAL checkpoint, skipping already-completed idempotent nodes. When the destructive `FLUSHALL` hits the Guardrail Gate, it's deterministically blocked, triggering safe replanning to the verified pool-sizing patch—while Monolith and Naive Multi-Agent crash or leak the destructive command."

---

### [1:45 – 2:10] Live Demo 3: Custom Incident Sandbox & Optional BYOK LLM
- **Actions on screen:**
  1. Click **Custom Incident** tab, click **Run Custom Incident**, watch all 6 agents diagnose `ledger-postgres` and render the custom topology & counterfactual curve live.
  2. Briefly toggle **BYOK LLM** button to show optional OpenAI-compatible/Ollama hook with `Deterministic Gates` pill active.
- **Voiceover:**
  > "Judges can also enter any custom topology and error log right in the browser—zero API keys needed—or plug in any OpenAI-compatible or local Ollama endpoint via BYOK while keeping all deterministic verification and safety gates enforced."

---

### [2:10 – 2:45] Empirical Proof: 2,016 Reproducible Trials & Closing
- **Actions on screen:**
  1. Click **Benchmarks** tab: show the pooled accuracy table (Monolith 45.1%, Naive Multi-Agent 31.9%, No-Verifier pure ablation 75.0%, **VeriGraph Full 100.0%**, McNemar $p < 10^{-10}$), and hover over the **0% → 50% Tool-Fault Stress Curve**.
  2. Quick 5-second cut to terminal showing `Ran 7 tests in 0.6s — OK`.
- **Voiceover:**
  > "We didn't guess reliability—we measured it across **2,016 reproducible controlled trials** over 12 microservice topologies and 6 fault regimes. The stress curve empirically shows naive multi-agent systems decaying *faster* than monoliths under tool faults, while VeriGraph sustains 100% verified remediation and 0% unsafe leakage at under 10 milliseconds median orchestration overhead. All source code, automated tests, benchmark scripts, and live deployment are linked on GitHub and Devpost. Thank you!"
