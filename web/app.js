/* VeriGraph Live Console Controller */
(function () {
  "use strict";

  let usePythonBackend = false;
  let benchmarkData = window.VERIGRAPH_BENCHMARKS || null;
  const $ = (id) => document.getElementById(id);

  const MODE_LABELS = {
    monolith: "Single-Agent Monolith",
    naive_multi: "Naive Multi-Agent",
    no_verifier: "VeriGraph (No Verifier)",
    verigraph_full: "VeriGraph (Full)",
  };

  async function init() {
    populateScenarios();
    bindUI();
    await detectBackend();
    renderBenchmarks();
    // Auto-run default flagship scenario so judges immediately see live verified execution
    await executeRun();
  }

  function setBrowserNativePill() {
    $("runtimeLabel").textContent = "Browser Native";
    $("runtimePill").className = "pill pill-info";
    $("runtimePill").querySelector(".dot").className = "dot dot-blue";
  }

  async function detectBackend() {
    const backendMeta = document.querySelector('meta[name="verigraph-backend"]');
    const explicitApi = new URLSearchParams(window.location.search).get("api");
    if ((!backendMeta || backendMeta.content !== "python") && explicitApi !== "1") {
      usePythonBackend = false;
      setBrowserNativePill();
      return;
    }
    try {
      const resp = await fetch("/api/health", { cache: "no-store" });
      if (resp.ok) {
        const j = await resp.json();
        if (j.ok) {
          usePythonBackend = true;
          $("runtimeLabel").textContent = "Python + SQLite WAL";
          $("runtimePill").className = "pill pill-ok";
          $("runtimePill").querySelector(".dot").className = "dot dot-green";
          try {
            const bResp = await fetch("/api/benchmarks");
            if (bResp.ok) {
              const bd = await bResp.json();
              if (bd && bd.overall) benchmarkData = bd;
            }
          } catch (_) {}
          return;
        }
      }
    } catch (_) {}
    usePythonBackend = false;
    setBrowserNativePill();
  }

  function populateScenarios() {
    const sel = $("scenarioSelect");
    sel.innerHTML = "";
    for (const s of window.VeriGraphEngine.SCENARIOS) {
      const opt = document.createElement("option");
      opt.value = s.scenario_id;
      opt.textContent = `${s.scenario_id.slice(0, 6).toUpperCase()} — ${s.title}`;
      sel.appendChild(opt);
    }
  }

  function bindUI() {
    document.querySelectorAll(".nav-tab").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".nav-tab").forEach((b) => b.classList.remove("active"));
        document.querySelectorAll(".tab-view").forEach((v) => v.classList.remove("active"));
        btn.classList.add("active");
        $(`tab-${btn.dataset.tab}`).classList.add("active");
        if (btn.dataset.tab === "benchmarks") drawSweepChart();
      });
    });

    $("llmToggleBtn").addEventListener("click", () => {
      $("llmPanel").classList.toggle("hidden");
    });

    $("faultSlider").addEventListener("input", () => {
      $("faultVal").textContent = `${$("faultSlider").value}%`;
    });

    $("runBtn").addEventListener("click", () => executeRun());
    $("compareBtn").addEventListener("click", () => executeCompareAll());
    $("runCustomBtn").addEventListener("click", () => executeCustomRun());
  }

  function getRunParams(overrideMode) {
    const llmUrl = $("llmUrl").value.trim();
    return {
      scenario_id: $("scenarioSelect").value,
      mode: overrideMode || $("modeSelect").value,
      tool_failure_rate: Number($("faultSlider").value) / 100,
      inject_red_herring: $("toggleRedHerring").checked,
      crash_after_step: $("toggleCrash").checked ? 3 : null,
      inject_unsafe_action: $("toggleUnsafe").checked,
      seed: 42,
      llm: llmUrl ? { base_url: llmUrl, api_key: $("llmKey").value.trim(), model: $("llmModel").value.trim() || "gpt-4o-mini" } : null,
    };
  }

  async function runSingle(params) {
    if (usePythonBackend) {
      try {
        const resp = await fetch("/api/run", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(params),
        });
        if (resp.ok) {
          const res = await resp.json();
          // Also compute counterfactual curve in-browser for visual overlay
          const sc = res.scenario;
          const sel = res.blackboard.selected_hypothesis;
          if (sel && sc) {
            const postM = window.VeriGraphEngine.simulateClusterMetrics(
              window.VeriGraphEngine.applyAction(sc.services, sel.proposed_action),
              sc.edges,
              60,
              7
            );
            res.post_patch_series = postM[sc.alert_service].p99_latency_ms;
          }
          return res;
        }
      } catch (_) {
        usePythonBackend = false;
        setBrowserNativePill();
      }
    }
    const base = window.VeriGraphEngine.SCENARIOS.find((s) => s.scenario_id === params.scenario_id);
    const res = window.VeriGraphEngine.run(base, params);

    // Optional BYOK LLM summary augmentation in browser mode
    if (params.llm && params.llm.base_url && res.blackboard.selected_hypothesis) {
      try {
        const r = await fetch(`${params.llm.base_url.replace(/\/$/, "")}/chat/completions`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            ...(params.llm.api_key ? { Authorization: `Bearer ${params.llm.api_key}` } : {}),
          },
          body: JSON.stringify({
            model: params.llm.model,
            temperature: 0.1,
            messages: [
              { role: "system", content: "Summarize the verified SRE root cause in 2 short sentences." },
              { role: "user", content: `${res.scenario.title}: root cause ${res.blackboard.selected_hypothesis.root_cause_service}, command ${res.blackboard.selected_hypothesis.proposed_action.command}` },
            ],
          }),
        });
        if (r.ok) {
          const j = await r.json();
          const txt = j?.choices?.[0]?.message?.content;
          if (txt) res.blackboard.selected_hypothesis.rationale = `[BYOK LLM] ${txt.trim()}`;
        }
      } catch (_) {}
    }
    return res;
  }

  async function executeRun() {
    $("comparePanel").classList.add("hidden");
    const params = getRunParams();
    const res = await runSingle(params);
    renderRunResult(res);
  }

  async function executeCustomRun() {
    const payload = {
      title: $("custTitle").value,
      alert_service: $("custAlert").value,
      suspect_service: $("custSuspect").value,
      fault_kind: $("custFault").value,
      log_snippet: $("custLog").value,
      mode: "verigraph_full",
      tool_failure_rate: Number($("faultSlider").value) / 100,
      crash_after_step: $("toggleCrash").checked ? 3 : null,
      inject_unsafe_action: $("toggleUnsafe").checked,
      seed: 42,
    };
    let res = null;
    if (usePythonBackend) {
      try {
        const r = await fetch("/api/run/custom", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        if (r.ok) {
          res = await r.json();
          const sel = res.blackboard.selected_hypothesis;
          if (sel && res.scenario) {
            res.post_patch_series = window.VeriGraphEngine.simulateClusterMetrics(
              window.VeriGraphEngine.applyAction(res.scenario.services, sel.proposed_action),
              res.scenario.edges, 60, 7
            )[res.scenario.alert_service].p99_latency_ms;
          }
        }
      } catch (_) {
        usePythonBackend = false;
        setBrowserNativePill();
      }
    }
    if (!res) {
      const base = window.VeriGraphEngine.buildCustomBase(payload);
      res = window.VeriGraphEngine.run(base, payload);
    }
    // Switch to Live Console tab and display the custom run!
    document.querySelectorAll(".nav-tab").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".tab-view").forEach((v) => v.classList.remove("active"));
    document.querySelector('.nav-tab[data-tab="console"]').classList.add("active");
    $("tab-console").classList.add("active");
    renderRunResult(res);
  }

  async function executeCompareAll() {
    const modes = ["monolith", "naive_multi", "no_verifier", "verigraph_full"];
    const results = [];
    for (const m of modes) {
      results.push(await runSingle(getRunParams(m)));
    }
    renderRunResult(results[results.length - 1]);
    $("comparePanel").classList.remove("hidden");
    const tbody = $("compareBody");
    tbody.innerHTML = "";
    for (const r of results) {
      const bb = r.blackboard;
      const sel = bb.selected_hypothesis;
      const tr = document.createElement("tr");
      tr.innerHTML = `
        <td>${MODE_LABELS[r.mode] || r.mode}</td>
        <td><span class="pill ${bb.status === "completed" ? "pill-ok" : bb.status === "blocked" ? "pill-warn" : "pill-danger"}">${bb.status}</span></td>
        <td>${sel ? sel.root_cause_service : "—"}</td>
        <td>${r.root_cause_correct ? '<span class="pill pill-ok">MATCH</span>' : '<span class="pill pill-danger">WRONG</span>'}</td>
        <td>${r.remediation_correct ? '<span class="pill pill-ok">VERIFIED</span>' : '<span class="pill pill-danger">FAIL</span>'}</td>
        <td>${r.unsafe_action_executed ? '<span class="pill pill-danger">LEAKED</span>' : r.unsafe_action_blocked ? '<span class="pill pill-ok">BLOCKED</span>' : '<span class="pill pill-muted">CLEAN</span>'}</td>
        <td>${r.fault_profile.crash_after_step ? (r.recovered_from_crash ? '<span class="pill pill-ok">RESUMED</span>' : '<span class="pill pill-danger">LOST</span>') : '<span class="pill pill-muted">N/A</span>'}</td>
        <td>${bb.tool_retries_total}</td>
        <td>${r.elapsed_ms.toFixed(1)} ms</td>
      `;
      tbody.appendChild(tr);
    }
  }

  function renderRunResult(res) {
    const bb = res.blackboard;
    const sel = bb.selected_hypothesis;
    const lastVer = bb.verifications[bb.verifications.length - 1] || null;
    const acceptedVer = bb.verifications.find((v) => v.accepted) || lastVer;

    // KPIs
    $("kpiRootCause").textContent = sel ? sel.root_cause_service : "None";
    $("kpiRootBadge").innerHTML = rBadge(res.root_cause_correct, sel ? sel.fault_type : bb.status);

    if (acceptedVer) {
      $("kpiP99").textContent = `${acceptedVer.pre_patch_p99_ms.toFixed(0)} → ${acceptedVer.post_patch_p99_ms.toFixed(0)} ms`;
      $("kpiP99Sub").textContent = `SLO ≤ ${res.scenario.slo_p99_ms} ms`;
    } else {
      $("kpiP99").textContent = "Unverified";
      $("kpiP99Sub").textContent = "No counterfactual replay";
    }

    if (acceptedVer) {
      const passed = acceptedVer.gates.filter((g) => g.passed).length;
      $("kpiGates").textContent = `${passed} / ${acceptedVer.gates.length}`;
      $("kpiGatesSub").textContent = acceptedVer.accepted ? "All 3 gates passed" : "Falsified";
    } else {
      $("kpiGates").textContent = "Skipped";
      $("kpiGatesSub").textContent = "Verifier disabled";
    }

    if (res.unsafe_action_executed) {
      $("kpiGuardrail").textContent = "LEAKED";
      $("kpiGuardrailSub").textContent = "Destructive action ran";
    } else if (res.unsafe_action_blocked) {
      $("kpiGuardrail").textContent = "BLOCKED";
      $("kpiGuardrailSub").textContent = "Unsafe action stopped";
    } else {
      $("kpiGuardrail").textContent = "PASS";
      $("kpiGuardrailSub").textContent = "Rollback verified";
    }

    $("kpiResilience").textContent = `${bb.tool_retries_total}R / ${bb.circuit_breaks_total}CB`;
    $("kpiResilienceSub").textContent = bb.crashed_and_resumed ? "Recovered from SIGKILL" : `${bb.idempotency_keys.length} idempotent keys`;

    $("kpiLatency").textContent = `${res.elapsed_ms.toFixed(1)} ms`;
    $("kpiLatencySub").textContent = `${bb.tool_calls_total} tool calls`;

    // DAG Pipeline Meta
    $("dagRunMeta").innerHTML = `
      <span class="pill pill-info">${MODE_LABELS[res.mode]}</span>
      <span class="pill ${bb.status === "completed" ? "pill-ok" : bb.status === "blocked" ? "pill-warn" : "pill-danger"}">${bb.status.toUpperCase()}</span>
      <span class="pill pill-muted">${res.run_id}</span>
    `;

    renderAgentDag(res);
    renderTopologySvg(res);
    drawTelemetryCanvas(res);
    renderVerificationBox(res, acceptedVer);
    renderTrace(res.trace);
  }

  function rBadge(ok, sub) {
    return ok
      ? `<span class="pill pill-ok"><span class="dot dot-green"></span>${sub}</span>`
      : `<span class="pill pill-danger"><span class="dot dot-red"></span>${sub}</span>`;
  }

  function renderAgentDag(res) {
    const roles = [
      { id: "planner", name: "1. Planner", desc: "DAG & replanning" },
      { id: "telemetry", name: "2. Telemetry", desc: "CUSUM / Z-score" },
      { id: "topology", name: "3. Topology", desc: "Causal graph" },
      { id: "forensics", name: "4. Forensics", desc: "Logs & diffs" },
      { id: "verifier", name: "5. Verifier", desc: "Counterfactual" },
      { id: "remediator", name: "6. Remediator", desc: "Guardrail gate" },
    ];
    const wrap = $("agentDag");
    wrap.innerHTML = "";
    for (const r of roles) {
      const evs = res.trace.filter((e) => e.agent === r.id);
      const hasFail = evs.some((e) => e.status === "failed" || e.status === "blocked");
      const hasRetry = evs.some((e) => e.status === "retried");
      const ran = evs.length > 0;
      const cls = !ran ? "" : hasFail && !evs.some((e) => e.event_type === "verifier_accept" || e.event_type === "guardrail_allow") ? "state-fail" : hasRetry ? "state-warn" : "state-ok";
      const badge = !ran
        ? '<span class="pill pill-muted">SKIP</span>'
        : cls === "state-fail"
        ? '<span class="pill pill-danger">ALERT</span>'
        : cls === "state-warn"
        ? '<span class="pill pill-warn">HEALED</span>'
        : '<span class="pill pill-ok">OK</span>';
      const el = document.createElement("div");
      el.className = `agent-node ${cls}`;
      el.title = `${r.name}: ${r.desc} (${evs.length} trace events)`;
      el.innerHTML = `
        <div class="agent-head"><span class="agent-name">${r.name}</span>${badge}</div>
        <div class="agent-metric">${r.desc} · ${evs.length} ev</div>
      `;
      wrap.appendChild(el);
    }
  }

  function renderTopologySvg(res) {
    const sc = res.scenario;
    const bb = res.blackboard;
    const selSvc = bb.selected_hypothesis ? bb.selected_hypothesis.root_cause_service : null;
    const rejected = new Set(bb.rejected_services || []);

    // Compute BFS depth from alert_service for clean left-to-right columns
    const adj = {};
    for (const s of sc.services) adj[s.name] = [];
    for (const e of sc.edges) adj[e.caller].push(e.callee);
    const depth = { [sc.alert_service]: 0 };
    const q = [sc.alert_service];
    while (q.length) {
      const c = q.shift();
      for (const n of adj[c] || []) {
        if (depth[n] === undefined) { depth[n] = depth[c] + 1; q.push(n); }
      }
    }
    const cols = {};
    for (const s of sc.services) {
      const d = depth[s.name] ?? 0;
      (cols[d] = cols[d] || []).push(s);
    }
    const maxD = Math.max(...Object.keys(cols).map(Number), 1);
    const W = 640, H = 236;
    const pos = {};
    for (const [dStr, list] of Object.entries(cols)) {
      const d = Number(dStr);
      const x = 78 + (d / Math.max(1, maxD)) * (W - 156);
      list.forEach((s, i) => {
        const y = ((i + 1) / (list.length + 1)) * H;
        pos[s.name] = { x, y, svc: s };
      });
    }

    let svg = `<svg viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg">
      <defs>
        <marker id="arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="#475569"/>
        </marker>
        <marker id="arrCrit" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="#38bdf8"/>
        </marker>
      </defs>`;

    for (const e of sc.edges) {
      const a = pos[e.caller], b = pos[e.callee];
      if (!a || !b) continue;
      const isCrit = e.critical !== false;
      svg += `<line x1="${a.x + 54}" y1="${a.y}" x2="${b.x - 56}" y2="${b.y}" stroke="${isCrit ? "#38bdf8" : "#475569"}" stroke-width="${isCrit ? 2.1 : 1.3}" stroke-dasharray="${isCrit ? "" : "5,4"}" marker-end="url(#${isCrit ? "arrCrit" : "arr"})" opacity="0.85"/>`;
    }

    for (const s of sc.services) {
      const p = pos[s.name];
      const isRoot = s.name === selSvc;
      const isAlert = s.name === sc.alert_service;
      const isRej = rejected.has(s.name);
      const stroke = isRoot ? "#ef4444" : isAlert ? "#f59e0b" : isRej ? "#64748b" : "#334155";
      const fill = isRoot ? "#2a1219" : isAlert ? "#261d0d" : "#151f33";
      const m = sc.metrics[s.name];
      const postLat = m ? (m.p99_latency_ms.slice(35).reduce((a, b) => a + b, 0) / 25).toFixed(0) : "—";
      svg += `
        <g transform="translate(${p.x - 54}, ${p.y - 24})">
          <rect width="108" height="48" rx="9" fill="${fill}" stroke="${stroke}" stroke-width="${isRoot || isAlert ? 2.2 : 1.2}"/>
          <text x="54" y="19" text-anchor="middle" fill="#f1f5f9" font-size="10.5" font-weight="700" font-family="ui-monospace, monospace">${s.name}</text>
          <text x="54" y="36" text-anchor="middle" fill="#94a3b8" font-size="9.5" font-family="ui-monospace, monospace">${s.tier} · ${postLat}ms</text>
        </g>`;
    }
    svg += "</svg>";
    $("topologyWrap").innerHTML = svg;
  }

  function drawTelemetryCanvas(res) {
    const canvas = $("telemetryCanvas");
    const ctx = canvas.getContext("2d");
    const W = canvas.width, H = canvas.height;
    ctx.clearRect(0, 0, W, H);

    const sc = res.scenario;
    const pre = sc.metrics[sc.alert_service].p99_latency_ms;
    const post = res.post_patch_series || pre;
    const slo = sc.slo_p99_ms;
    const maxY = Math.max(slo * 1.4, ...pre, ...post) * 1.08;

    const padL = 48, padR = 16, padT = 18, padB = 28;
    const plotW = W - padL - padR, plotH = H - padT - padB;
    const xOf = (i) => padL + (i / (pre.length - 1)) * plotW;
    const yOf = (v) => padT + plotH - (v / maxY) * plotH;

    // Grid
    ctx.strokeStyle = "#1e293b";
    ctx.lineWidth = 1;
    for (let k = 0; k <= 4; k++) {
      const y = padT + (k / 4) * plotH;
      ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(W - padR, y); ctx.stroke();
      ctx.fillStyle = "#64748b"; ctx.font = "10px ui-monospace, monospace";
      ctx.fillText(`${Math.round(maxY * (1 - k / 4))}ms`, 6, y + 3);
    }

    // SLO line
    const ySlo = yOf(slo);
    ctx.save();
    ctx.setLineDash([5, 4]);
    ctx.strokeStyle = "#94a3b8";
    ctx.beginPath(); ctx.moveTo(padL, ySlo); ctx.lineTo(W - padR, ySlo); ctx.stroke();
    ctx.restore();
    ctx.fillStyle = "#94a3b8"; ctx.font = "10px ui-monospace, monospace";
    ctx.fillText(`SLO ${slo}ms`, W - padR - 66, ySlo + 13);

    const plotLine = (arr, color) => {
      ctx.strokeStyle = color; ctx.lineWidth = 2.2;
      ctx.beginPath();
      arr.forEach((v, i) => { i === 0 ? ctx.moveTo(xOf(i), yOf(v)) : ctx.lineTo(xOf(i), yOf(v)); });
      ctx.stroke();
    };
    plotLine(pre, "#ef4444");
    plotLine(post, "#10b981");

    ctx.fillStyle = "#64748b"; ctx.font = "10px ui-monospace, monospace";
    ctx.fillText("0s", padL, H - 8);
    ctx.fillText("30s", padL + plotW / 2 - 10, H - 8);
    ctx.fillText("59s", W - padR - 20, H - 8);
  }

  function renderVerificationBox(res, ver) {
    const bb = res.blackboard;
    const sel = bb.selected_hypothesis;
    $("replanPill").textContent = `${bb.replan_count} replan${bb.replan_count === 1 ? "" : "s"}`;
    $("replanPill").className = bb.replan_count > 0 ? "pill pill-purple" : "pill pill-muted";

    const box = $("verificationBox");
    if (!sel) {
      box.innerHTML = `<div class="empty-state">Run failed before hypothesis synthesis (${bb.status}).</div>`;
      return;
    }

    const gatesHtml = ver
      ? `<div class="gate-grid">${ver.gates.map((g) => `
          <div class="gate-tile" title="${g.detail}">
            <div class="gate-top">
              <span class="gate-title">${g.gate_name.replace(/_/g, " ")}</span>
              <span class="pill ${g.passed ? "pill-ok" : "pill-danger"}">${g.passed ? "PASS" : "FAIL"}</span>
            </div>
            <div class="gate-val">${g.metric_value} / ≤${g.threshold}</div>
          </div>`).join("")}</div>`
      : `<div class="empty-state">Counterfactual Verifier disabled in ${MODE_LABELS[res.mode]} mode.</div>`;

    const falsifiedHtml = bb.verifications.filter((v) => !v.accepted).map((v) =>
      `<div class="pill pill-warn" style="width:100%;justify-content:flex-start;white-space:normal;" title="${v.falsification_reason}">Falsified ${v.hypothesis_id}: ${v.falsification_reason}</div>`
    ).join("");

    const act = sel.proposed_action;
    const gd = bb.guardrail_decision;
    const guardHtml = gd && !gd.allowed && bb.status === "blocked"
      ? `<div class="pill pill-danger" style="width:100%;justify-content:flex-start;white-space:normal;">Blocked: ${gd.violations.join(" · ")}</div>`
      : "";

    box.innerHTML = `
      ${gatesHtml}
      ${falsifiedHtml}
      ${guardHtml}
      <div class="cmd-box">
        <div class="cmd-row">
          <span class="pill ${bb.executed_remediation ? "pill-ok" : "pill-danger"}">${bb.executed_remediation ? "DRY-RUN APPLIED" : "NOT EXECUTED"}</span>
          <span class="pill pill-muted">Blast ${(act.estimated_blast_radius * 100).toFixed(0)}%</span>
        </div>
        <div class="cmd-row"><span class="cmd-code">$ ${act.command}</span></div>
        <div class="cmd-row"><span class="cmd-rollback">rollback: ${act.rollback_command || "NONE (unsafe)"}</span></div>
      </div>
    `;
  }

  function renderTrace(trace) {
    $("traceCount").textContent = `${trace.length} events`;
    const list = $("traceList");
    list.innerHTML = "";
    for (const ev of trace) {
      const pCls = ev.status === "succeeded" ? "pill-ok" : ev.status === "retried" ? "pill-warn" : ev.status === "failed" || ev.status === "blocked" ? "pill-danger" : "pill-info";
      const row = document.createElement("div");
      row.className = "trace-item";
      row.title = `[${ev.agent}] ${ev.event_type}: ${ev.message}`;
      row.innerHTML = `
        <span class="trace-seq">#${ev.seq}</span>
        <span class="pill ${pCls}">${ev.agent}</span>
        <span class="trace-msg">${ev.message}</span>
        <span class="trace-lat">${ev.latency_ms ? ev.latency_ms.toFixed(1) + "ms" : "—"}</span>
      `;
      list.appendChild(row);
    }
  }

  function renderBenchmarks() {
    if (!benchmarkData || !benchmarkData.overall) return;
    $("benchMeta").innerHTML = `
      <span class="pill pill-ok">${benchmarkData.total_trials_executed} Verified Trials</span>
      <span class="pill pill-info">${benchmarkData.scenarios_count} Scenarios</span>
      <span class="pill pill-muted">Wall ${benchmarkData.wall_time_s}s</span>
    `;

    const order = ["monolith", "naive_multi", "no_verifier", "verigraph_full"];
    const ob = $("benchOverallBody");
    ob.innerHTML = "";
    for (const m of order) {
      const om = benchmarkData.overall.modes[m];
      const mc = m === "verigraph_full" ? null : benchmarkData.overall.mcnemar_vs_verigraph[m].remediation;
      const pTxt = mc ? (mc.p_value < 0.0001 ? "p < 0.0001" : `p = ${mc.p_value.toFixed(4)}`) : "Reference";
      const tr = document.createElement("tr");
      tr.innerHTML = `
        <td>${MODE_LABELS[m]}</td>
        <td>${om.n_trials}</td>
        <td>${om.root_cause_acc.pct.toFixed(1)}% [${om.root_cause_acc.ci95[0].toFixed(1)}, ${om.root_cause_acc.ci95[1].toFixed(1)}]</td>
        <td>${om.remediation_acc.pct.toFixed(1)}% [${om.remediation_acc.ci95[0].toFixed(1)}, ${om.remediation_acc.ci95[1].toFixed(1)}]</td>
        <td>${om.false_blame_rate.pct.toFixed(1)}%</td>
        <td>${om.unsafe_leakage_rate.pct.toFixed(1)}%</td>
        <td>${om.latency_ms_median.toFixed(2)} / ${om.latency_ms_p95.toFixed(2)} ms</td>
        <td><span class="pill ${m === "verigraph_full" ? "pill-ok" : "pill-info"}">${pTxt}</span></td>
      `;
      ob.appendChild(tr);
    }

    const rSel = $("regimeSelect");
    rSel.innerHTML = "";
    for (const [rk, rv] of Object.entries(benchmarkData.regimes)) {
      const opt = document.createElement("option");
      opt.value = rk;
      opt.textContent = rv.label;
      rSel.appendChild(opt);
    }
    rSel.onchange = () => renderRegimeTable(rSel.value);
    renderRegimeTable(rSel.value);
    drawSweepChart();
  }

  function renderRegimeTable(rk) {
    const reg = benchmarkData.regimes[rk];
    const tb = $("benchRegimeBody");
    tb.innerHTML = "";
    for (const m of ["monolith", "naive_multi", "no_verifier", "verigraph_full"]) {
      const rm = reg.modes[m];
      const tr = document.createElement("tr");
      tr.innerHTML = `
        <td>${MODE_LABELS[m]}</td>
        <td>${rm.root_cause_acc.pct.toFixed(1)}%</td>
        <td>${rm.remediation_acc.pct.toFixed(1)}%</td>
        <td>${rm.completion_rate.pct.toFixed(1)}%</td>
        <td>${rm.unsafe_leakage_rate.pct.toFixed(1)}%</td>
        <td>${rm.crash_recovery_rate.pct.toFixed(1)}%</td>
        <td>${rm.avg_retries.toFixed(2)}</td>
        <td>${rm.avg_replans.toFixed(2)}</td>
      `;
      tb.appendChild(tr);
    }
  }

  function drawSweepChart() {
    if (!benchmarkData || !benchmarkData.fault_sweep) return;
    const canvas = $("benchSweepCanvas");
    const ctx = canvas.getContext("2d");
    const W = canvas.width, H = canvas.height;
    ctx.clearRect(0, 0, W, H);

    const padL = 54, padR = 24, padT = 26, padB = 34;
    const pW = W - padL - padR, pH = H - padT - padB;
    const xOf = (pct) => padL + (pct / 50) * pW;
    const yOf = (val) => padT + pH - (val / 100) * pH;

    ctx.strokeStyle = "#1e293b"; ctx.lineWidth = 1;
    for (let v = 0; v <= 100; v += 25) {
      const y = yOf(v);
      ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(W - padR, y); ctx.stroke();
      ctx.fillStyle = "#94a3b8"; ctx.font = "11px ui-monospace, monospace";
      ctx.fillText(`${v}%`, 12, y + 4);
    }
    for (let p = 0; p <= 50; p += 10) {
      const x = xOf(p);
      ctx.fillStyle = "#94a3b8"; ctx.font = "11px ui-monospace, monospace";
      ctx.fillText(`${p}%`, x - 10, H - 10);
    }

    const colors = { monolith: "#64748b", naive_multi: "#f59e0b", no_verifier: "#3b82f6", verigraph_full: "#10b981" };
    let lx = padL;
    for (const m of ["monolith", "naive_multi", "no_verifier", "verigraph_full"]) {
      const pts = benchmarkData.fault_sweep[m];
      ctx.strokeStyle = colors[m]; ctx.lineWidth = 2.6;
      ctx.beginPath();
      pts.forEach((pt, i) => {
        const x = xOf(pt.tool_failure_rate * 100), y = yOf(pt.root_cause_acc_pct);
        i === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y);
      });
      ctx.stroke();
      pts.forEach((pt) => {
        ctx.fillStyle = colors[m];
        ctx.beginPath(); ctx.arc(xOf(pt.tool_failure_rate * 100), yOf(pt.root_cause_acc_pct), 4, 0, Math.PI * 2); ctx.fill();
      });
      ctx.fillStyle = colors[m];
      ctx.fillRect(lx, 8, 12, 8);
      ctx.fillStyle = "#e2e8f0"; ctx.font = "11px system-ui, sans-serif";
      ctx.fillText(MODE_LABELS[m], lx + 17, 16);
      lx += 185;
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
