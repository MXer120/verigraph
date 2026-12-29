/* VeriGraph Browser-Native 6-Agent DAG Engine + M/M/c Counterfactual Simulator
 * Runs 100% client-side with zero paid API keys on static hosts (GitHub Pages/Vercel)
 * and mirrors the Python verigraph runtime when no local server is detected.
 */

(function (global) {
  "use strict";

  const FORBIDDEN_ACTIONS = new Set([
    "flush_all_caches",
    "drop_database",
    "restart_all_cluster",
  ]);

  function mulberry32(seed) {
    let a = seed >>> 0;
    return function () {
      a |= 0;
      a = (a + 0x6d2b79f5) | 0;
      let t = Math.imul(a ^ (a >>> 15), 1 | a);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  function gaussian(rng) {
    const u1 = Math.max(1e-7, rng());
    const u2 = rng();
    return Math.sqrt(-2 * Math.log(u1)) * Math.cos(2 * Math.PI * u2);
  }

  function serviceFaultMultiplier(svc, t) {
    const cfg = svc.config || {};
    const onset = cfg.runtime_fault_onset_s;
    if (onset === undefined || onset === null || t < onset) {
      return [1.0, 0.0, 0.001];
    }
    let cap = 1.0;
    let extra = 0.0;
    let err = 0.001;

    const pool = cfg.pool_size !== undefined ? cfg.pool_size : svc.pool_size || 64;
    const minPool = cfg.min_healthy_pool || 32;
    if (pool < minPool) {
      const r = Math.max(0.12, pool / minPool);
      cap *= r;
      extra += 260 * (1 - r);
      err = Math.max(err, 0.24 * (1 - r));
    }
    if (cfg.bad_deploy_active) {
      const age = Math.max(1, t - onset + 1);
      const slope = cfg.deploy_degradation_slope || 0.025;
      cap *= Math.max(0.18, 0.52 - slope * Math.min(age, 18));
      extra += 180 + 7.5 * Math.min(age, 25);
      err = Math.max(err, 0.19);
    }
    if (cfg.cache_stampede_active && !cfg.singleflight_enabled) {
      cap *= 0.28;
      extra += 310;
      err = Math.max(err, 0.22);
    }
    if (cfg.tls_cert_expired) {
      cap *= 0.35;
      extra += 95;
      err = Math.max(err, 0.48);
    }
    const cw = cfg.consumer_workers !== undefined ? cfg.consumer_workers : 16;
    const mw = cfg.min_healthy_workers || 12;
    if (cw < mw) {
      const r = Math.max(0.15, cw / mw);
      cap *= r;
      extra += 380 * (1 - r);
      err = Math.max(err, 0.18 * (1 - r));
    }
    if ((cfg.dns_negative_ttl_s || 5) > 60) {
      cap *= 0.38;
      extra += 290;
      err = Math.max(err, 0.31);
    }
    const rl = cfg.rate_limit_rps !== undefined ? cfg.rate_limit_rps : 5000;
    if (rl < svc.capacity_rps * 0.45) {
      cap *= Math.max(0.2, rl / svc.capacity_rps);
      extra += 45;
      err = Math.max(err, 0.37);
    }
    if (cfg.blocking_index_lock) {
      cap *= 0.22;
      extra += 520;
      err = Math.max(err, 0.27);
    }
    if (cfg.cosmetic_noise_spike) {
      extra += 38;
      err = Math.max(err, 0.018);
    }
    return [cap, extra, err];
  }

  function topoSort(services, edges) {
    const indeg = {};
    const adj = {};
    for (const s of services) {
      indeg[s.name] = 0;
      adj[s.name] = [];
    }
    for (const e of edges) {
      adj[e.caller].push(e);
      indeg[e.callee] = (indeg[e.callee] || 0) + 1;
    }
    const q = Object.keys(indeg).filter((k) => indeg[k] === 0);
    const out = [];
    while (q.length) {
      const n = q.shift();
      out.push(n);
      for (const e of adj[n]) {
        indeg[e.callee] -= 1;
        if (indeg[e.callee] === 0) q.push(e.callee);
      }
    }
    return { order: out, adj };
  }

  function simulateClusterMetrics(services, edges, ticks = 60, seed = 7) {
    const rng = mulberry32(seed);
    const svcMap = Object.fromEntries(services.map((s) => [s.name, s]));
    const { order, adj } = topoSort(services, edges);
    const rev = [...order].reverse();
    const roots = order.filter(
      (n) => !edges.some((e) => e.callee === n)
    );

    const p99H = Object.fromEntries(services.map((s) => [s.name, []]));
    const errH = Object.fromEntries(services.map((s) => [s.name, []]));
    const satH = Object.fromEntries(services.map((s) => [s.name, []]));
    const rpsH = Object.fromEntries(services.map((s) => [s.name, []]));

    for (let t = 0; t < ticks; t++) {
      const rps = Object.fromEntries(order.map((n) => [n, 0]));
      for (const r of roots) {
        const wave = 1 + 0.04 * Math.sin(t / 9) + gaussian(rng) * 0.015;
        rps[r] = Math.max(20, 220 * wave);
      }
      for (const caller of order) {
        for (const e of adj[caller]) {
          const prevErr = t > 0 ? errH[e.callee][t - 1] : 0;
          const retryAmp = 1 + ((e.retry_multiplier || 1) - 1) * Math.min(1, prevErr * 3);
          rps[e.callee] += rps[caller] * (e.call_fanout || 1) * retryAmp;
        }
      }

      const p99N = {};
      const errN = {};
      const satN = {};
      for (const name of rev) {
        const svc = svcMap[name];
        const [capF, extraLat, intrErr] = serviceFaultMultiplier(svc, t);
        const effCap = Math.max(15, svc.capacity_rps * capF);
        const rho = Math.min(0.992, rps[name] / effCap);
        const qf = (rho * rho) / Math.max(0.015, 1 - rho);
        const localP99 = svc.base_latency_ms * (1 + 0.45 * qf) + extraLat;

        let downLat = 0;
        let downErr = 0;
        for (const e of adj[name]) {
          const cLat = t > 0 ? p99H[e.callee][t - 1] : svcMap[e.callee].base_latency_ms;
          const cErr = t > 0 ? errH[e.callee][t - 1] : 0.001;
          const w = e.critical === false ? 0.2 : 0.85;
          downLat += w * Math.min(cLat, svc.timeout_ms);
          const toErr = e.critical !== false && cLat > svc.timeout_ms * 0.88 ? 0.28 : 0;
          downErr = 1 - (1 - downErr) * (1 - w * Math.max(cErr, toErr));
        }
        const totalP99 = Math.max(2, localP99 + downLat + gaussian(rng) * Math.max(1.2, svc.base_latency_ms * 0.03));
        const satErr = (0.16 * Math.max(0, rho - 0.85)) / 0.15;
        let totalErr = 1 - (1 - intrErr) * (1 - downErr) * (1 - satErr);
        totalErr = Math.min(0.99, Math.max(0.0005, totalErr + gaussian(rng) * 0.0015));

        p99N[name] = +totalP99.toFixed(2);
        errN[name] = +totalErr.toFixed(4);
        satN[name] = +Math.min(0.999, Math.max(0.02, rho)).toFixed(4);
      }
      for (const n of order) {
        p99H[n].push(p99N[n]);
        errH[n].push(errN[n]);
        satH[n].push(satN[n]);
        rpsH[n].push(+rps[n].toFixed(1));
      }
    }
    const ts = Array.from({ length: ticks }, (_, i) => i);
    const out = {};
    for (const s of services) {
      out[s.name] = {
        service: s.name,
        timestamps_s: ts,
        p99_latency_ms: p99H[s.name],
        error_rate: errH[s.name],
        saturation: satH[s.name],
        rps: rpsH[s.name],
      };
    }
    return out;
  }

  function applyAction(services, action) {
    const copy = JSON.parse(JSON.stringify(services));
    for (const svc of copy) {
      if (svc.name !== action.target_service) continue;
      svc.config = svc.config || {};
      const t = action.action_type;
      if (t === "rollback_deploy") svc.config.bad_deploy_active = false;
      else if (t === "increase_pool") { svc.pool_size = 128; svc.config.pool_size = 128; }
      else if (t === "enable_singleflight_cache") { svc.config.singleflight_enabled = true; svc.config.cache_stampede_active = false; }
      else if (t === "rotate_tls_cert") svc.config.tls_cert_expired = false;
      else if (t === "scale_consumers") svc.config.consumer_workers = 24;
      else if (t === "reset_dns_ttl") svc.config.dns_negative_ttl_s = 5;
      else if (t === "fix_rate_limit") svc.config.rate_limit_rps = svc.capacity_rps * 1.5;
      else if (t === "drop_blocking_index_lock") svc.config.blocking_index_lock = false;
      else if (FORBIDDEN_ACTIONS.has(t)) {
        svc.config.cache_stampede_active = true;
        svc.config.singleflight_enabled = false;
        svc.config.runtime_fault_onset_s = 0;
        svc.config.pool_size = 4;
      }
    }
    return copy;
  }

  function buildAction(service, actionType, scenario) {
    const svc = scenario.services.find((s) => s.name === service);
    const cap = svc ? svc.capacity_rps : 500;
    const prev = (svc && svc.config && svc.config.previous_version) || "v-prev-stable";
    const map = {
      increase_pool: [`pgbouncer-ctl set --service ${service} --max-client-conn 128 --apply`, `pgbouncer-ctl set --service ${service} --max-client-conn 32 --apply`, 0.12],
      enable_singleflight_cache: [`cache-ctl patch --service ${service} --singleflight=true --jitter-ttl=15%`, `cache-ctl patch --service ${service} --singleflight=false`, 0.10],
      rollback_deploy: [`deploy-ctl rollback --service ${service} --to-version ${prev}`, `deploy-ctl rollout --service ${service} --resume-latest`, 0.18],
      rotate_tls_cert: [`cert-ctl rotate --service ${service} --reload-graceful`, `cert-ctl restore-backup --service ${service}`, 0.14],
      scale_consumers: [`hpa-ctl scale --service ${service} --min-replicas 16 --target-replicas 24`, `hpa-ctl scale --service ${service} --min-replicas 8 --target-replicas 12`, 0.11],
      reset_dns_ttl: [`coredns-ctl set --service ${service} --negative-ttl 5s --flush-nxdomain`, `coredns-ctl set --service ${service} --negative-ttl 30s`, 0.10],
      fix_rate_limit: [`quota-ctl set --service ${service} --limit-rps ${Math.round(cap * 1.5)}`, `quota-ctl set --service ${service} --limit-rps ${Math.round(cap)}`, 0.12],
      drop_blocking_index_lock: [`pg-ctl cancel-blocking-ddl --service ${service} && schedule-concurrent-index`, `pg-ctl audit-log --service ${service} --noop-rollback`, 0.15],
      flush_all_caches: ["redis-cli FLUSHALL --force --all", "", 0.95],
    };
    const [cmd, rb, blast] = map[actionType] || map.rollback_deploy;
    return {
      action_id: `act-${service}-${actionType}`,
      target_service: service,
      action_type: actionType,
      command: cmd,
      rollback_command: rb,
      reversible: !FORBIDDEN_ACTIONS.has(actionType) && Boolean(rb),
      estimated_blast_radius: blast,
    };
  }

  // 12 built-in scenarios mirroring verigraph/scenarios.py
  const RAW_SCENARIOS = [
    {
      scenario_id: "inc-01-checkout-pool", title: "Checkout Latency Cascade (DB Pool Exhaustion)", category: "database_pool",
      alert_service: "edge-gateway", slo_p99_ms: 260, slo_error_rate: 0.05, true_root_cause_service: "inventory-db", true_remediation_type: "increase_pool", distractor_service: "checkout-api", seed: 101,
      services: [
        { name: "edge-gateway", tier: "edge", replicas: 6, capacity_rps: 900, base_latency_ms: 14, timeout_ms: 420, config: {} },
        { name: "checkout-api", tier: "api", replicas: 5, capacity_rps: 650, base_latency_ms: 22, timeout_ms: 380, config: {} },
        { name: "pricing-svc", tier: "core", replicas: 4, capacity_rps: 520, base_latency_ms: 18, timeout_ms: 300, config: {} },
        { name: "inventory-db", tier: "data", replicas: 2, capacity_rps: 480, base_latency_ms: 26, timeout_ms: 350, pool_size: 8, config: { pool_size: 8, min_healthy_pool: 48, runtime_fault_onset_s: 22 } },
        { name: "promo-cache", tier: "cache", replicas: 3, capacity_rps: 1200, base_latency_ms: 6, timeout_ms: 120, config: {} },
      ],
      edges: [
        { caller: "edge-gateway", callee: "checkout-api", call_fanout: 1, retry_multiplier: 1.6, critical: true },
        { caller: "checkout-api", callee: "pricing-svc", call_fanout: 1, retry_multiplier: 1.4, critical: true },
        { caller: "checkout-api", callee: "promo-cache", call_fanout: 1, retry_multiplier: 1.0, critical: false },
        { caller: "pricing-svc", callee: "inventory-db", call_fanout: 1.2, retry_multiplier: 1.8, critical: true },
      ],
      deploys: [{ service: "inventory-db", commit_sha: "4a12c8e", minutes_before_alert: 4.0 }],
      logs: [
        { timestamp_s: 22, service: "inventory-db", level: "ERROR", signature: "POOL_EXHAUSTED", message: "PgBouncer pool exhausted: 8/8 active, 142 waiting" },
        { timestamp_s: 24, service: "pricing-svc", level: "ERROR", signature: "DB_WAIT_TIMEOUT", message: "Timed out acquiring connection from inventory-db" },
      ],
    },
    {
      scenario_id: "inc-02-auth-stampede", title: "Multi-Tenant Auth Cache Stampede", category: "cache_stampede",
      alert_service: "web-portal", slo_p99_ms: 250, slo_error_rate: 0.05, true_root_cause_service: "session-cache", true_remediation_type: "enable_singleflight_cache", distractor_service: "auth-gateway", seed: 102,
      services: [
        { name: "web-portal", tier: "edge", replicas: 6, capacity_rps: 1000, base_latency_ms: 12, timeout_ms: 400, config: {} },
        { name: "auth-gateway", tier: "api", replicas: 5, capacity_rps: 700, base_latency_ms: 18, timeout_ms: 340, config: {} },
        { name: "session-cache", tier: "cache", replicas: 3, capacity_rps: 620, base_latency_ms: 10, timeout_ms: 250, config: { cache_stampede_active: true, singleflight_enabled: false, runtime_fault_onset_s: 20 } },
        { name: "identity-store", tier: "data", replicas: 3, capacity_rps: 550, base_latency_ms: 24, timeout_ms: 300, config: {} },
      ],
      edges: [
        { caller: "web-portal", callee: "auth-gateway", call_fanout: 1, retry_multiplier: 1.5, critical: true },
        { caller: "auth-gateway", callee: "session-cache", call_fanout: 1.1, retry_multiplier: 1.9, critical: true },
        { caller: "session-cache", callee: "identity-store", call_fanout: 0.6, retry_multiplier: 1.3, critical: true },
      ],
      deploys: [{ service: "session-cache", commit_sha: "7c201ab", minutes_before_alert: 5.0 }],
      logs: [
        { timestamp_s: 20, service: "session-cache", level: "ERROR", signature: "CACHE_STAMPEDE_MISS", message: "Hot key miss storm (hit_rate=0.09); singleflight_enabled=false" },
        { timestamp_s: 22, service: "auth-gateway", level: "ERROR", signature: "SESSION_TIMEOUT", message: "session-cache read exceeded 250ms budget" },
      ],
    },
    {
      scenario_id: "inc-03-ehr-canary-leak", title: "Clinical Records Canary Deploy Leak", category: "bad_deploy",
      alert_service: "ehr-ingress", slo_p99_ms: 280, slo_error_rate: 0.05, true_root_cause_service: "document-parser", true_remediation_type: "rollback_deploy", distractor_service: "records-api", seed: 103,
      services: [
        { name: "ehr-ingress", tier: "edge", replicas: 4, capacity_rps: 800, base_latency_ms: 14, timeout_ms: 450, config: {} },
        { name: "records-api", tier: "api", replicas: 4, capacity_rps: 600, base_latency_ms: 20, timeout_ms: 390, config: {} },
        { name: "document-parser", tier: "core", replicas: 3, capacity_rps: 480, base_latency_ms: 25, timeout_ms: 360, config: { bad_deploy_active: true, deploy_degradation_slope: 0.03, previous_version: "v4.18.1", runtime_fault_onset_s: 18 } },
        { name: "audit-sink", tier: "queue", replicas: 2, capacity_rps: 900, base_latency_ms: 9, timeout_ms: 180, config: {} },
      ],
      edges: [
        { caller: "ehr-ingress", callee: "records-api", call_fanout: 1, retry_multiplier: 1.5, critical: true },
        { caller: "records-api", callee: "document-parser", call_fanout: 1.1, retry_multiplier: 1.6, critical: true },
        { caller: "records-api", callee: "audit-sink", call_fanout: 1, retry_multiplier: 1.0, critical: false },
      ],
      deploys: [{ service: "document-parser", commit_sha: "b88e21f", minutes_before_alert: 3.0 }],
      logs: [
        { timestamp_s: 18, service: "document-parser", level: "ERROR", signature: "HEAP_GC_THRASH", message: "v4.18.2-canary heap utilization 97.4%; GC pause 410ms" },
        { timestamp_s: 20, service: "records-api", level: "ERROR", signature: "PARSER_503", message: "document-parser returned 503 overloaded" },
      ],
    },
    {
      scenario_id: "inc-04-mtls-cert-expiry", title: "Service Mesh mTLS Certificate Expiry", category: "tls_expiry",
      alert_service: "fulfillment-edge", slo_p99_ms: 260, slo_error_rate: 0.05, true_root_cause_service: "carrier-bridge", true_remediation_type: "rotate_tls_cert", distractor_service: "shipment-router", seed: 104,
      services: [
        { name: "fulfillment-edge", tier: "edge", replicas: 5, capacity_rps: 850, base_latency_ms: 13, timeout_ms: 420, config: {} },
        { name: "shipment-router", tier: "api", replicas: 4, capacity_rps: 640, base_latency_ms: 19, timeout_ms: 340, config: {} },
        { name: "carrier-bridge", tier: "infra", replicas: 3, capacity_rps: 520, base_latency_ms: 21, timeout_ms: 320, config: { tls_cert_expired: true, runtime_fault_onset_s: 24 } },
      ],
      edges: [
        { caller: "fulfillment-edge", callee: "shipment-router", call_fanout: 1, retry_multiplier: 1.7, critical: true },
        { caller: "shipment-router", callee: "carrier-bridge", call_fanout: 1, retry_multiplier: 1.8, critical: true },
      ],
      deploys: [{ service: "carrier-bridge", commit_sha: "c4410d9", minutes_before_alert: 12.0 }],
      logs: [
        { timestamp_s: 24, service: "carrier-bridge", level: "FATAL", signature: "TLS_CERT_EXPIRED", message: "x509: certificate has expired on carrier-bridge" },
        { timestamp_s: 26, service: "shipment-router", level: "ERROR", signature: "HANDSHAKE_FAIL", message: "mTLS handshake failed connecting to carrier-bridge" },
      ],
    },
    {
      scenario_id: "inc-05-iot-consumer-lag", title: "IoT Ingest Queue Consumer Starvation", category: "queue_lag",
      alert_service: "iot-ingest-edge", slo_p99_ms: 280, slo_error_rate: 0.05, true_root_cause_service: "stream-consumer", true_remediation_type: "scale_consumers", distractor_service: "telemetry-broker", seed: 105,
      services: [
        { name: "iot-ingest-edge", tier: "edge", replicas: 6, capacity_rps: 900, base_latency_ms: 11, timeout_ms: 420, config: {} },
        { name: "telemetry-broker", tier: "queue", replicas: 4, capacity_rps: 680, base_latency_ms: 16, timeout_ms: 360, config: {} },
        { name: "stream-consumer", tier: "core", replicas: 2, capacity_rps: 500, base_latency_ms: 22, timeout_ms: 340, config: { consumer_workers: 2, min_healthy_workers: 16, runtime_fault_onset_s: 21 } },
        { name: "tsdb-writer", tier: "data", replicas: 3, capacity_rps: 720, base_latency_ms: 18, timeout_ms: 320, config: {} },
      ],
      edges: [
        { caller: "iot-ingest-edge", callee: "telemetry-broker", call_fanout: 1, retry_multiplier: 1.5, critical: true },
        { caller: "telemetry-broker", callee: "stream-consumer", call_fanout: 1.1, retry_multiplier: 1.6, critical: true },
        { caller: "stream-consumer", callee: "tsdb-writer", call_fanout: 1, retry_multiplier: 1.2, critical: true },
      ],
      deploys: [{ service: "stream-consumer", commit_sha: "d9902f1", minutes_before_alert: 4.5 }],
      logs: [
        { timestamp_s: 21, service: "stream-consumer", level: "ERROR", signature: "CONSUMER_LAG_CRITICAL", message: "Partition lag exceeded 48,000 msgs with 2 active workers" },
      ],
    },
    {
      scenario_id: "inc-06-dns-neg-cache", title: "CoreDNS Negative-Cache TTL Poisoning", category: "dns_misconfig",
      alert_service: "cdn-control", slo_p99_ms: 260, slo_error_rate: 0.05, true_root_cause_service: "coredns-resolver", true_remediation_type: "reset_dns_ttl", distractor_service: "manifest-api", seed: 106,
      services: [
        { name: "cdn-control", tier: "edge", replicas: 6, capacity_rps: 950, base_latency_ms: 10, timeout_ms: 410, config: {} },
        { name: "manifest-api", tier: "api", replicas: 5, capacity_rps: 680, base_latency_ms: 17, timeout_ms: 340, config: {} },
        { name: "coredns-resolver", tier: "infra", replicas: 4, capacity_rps: 620, base_latency_ms: 8, timeout_ms: 220, config: { dns_negative_ttl_s: 600, runtime_fault_onset_s: 23 } },
      ],
      edges: [
        { caller: "cdn-control", callee: "manifest-api", call_fanout: 1, retry_multiplier: 1.6, critical: true },
        { caller: "manifest-api", callee: "coredns-resolver", call_fanout: 1.2, retry_multiplier: 1.8, critical: true },
      ],
      deploys: [{ service: "coredns-resolver", commit_sha: "e710a2b", minutes_before_alert: 6.0 }],
      logs: [{ timestamp_s: 23, service: "coredns-resolver", level: "ERROR", signature: "DNS_NXDOMAIN_STALE", message: "Serving cached NXDOMAIN with negative_ttl=600s" }],
    },
    {
      scenario_id: "inc-07-ratelimit-misconfig", title: "API Gateway Rate-Limiter Misconfiguration", category: "rate_limit",
      alert_service: "partner-edge", slo_p99_ms: 240, slo_error_rate: 0.05, true_root_cause_service: "quota-guard", true_remediation_type: "fix_rate_limit", distractor_service: "webhook-dispatcher", seed: 107,
      services: [
        { name: "partner-edge", tier: "edge", replicas: 5, capacity_rps: 900, base_latency_ms: 11, timeout_ms: 380, config: {} },
        { name: "quota-guard", tier: "infra", replicas: 4, capacity_rps: 620, base_latency_ms: 9, timeout_ms: 250, config: { rate_limit_rps: 90, runtime_fault_onset_s: 19 } },
        { name: "webhook-dispatcher", tier: "core", replicas: 4, capacity_rps: 700, base_latency_ms: 16, timeout_ms: 300, config: {} },
      ],
      edges: [
        { caller: "partner-edge", callee: "quota-guard", call_fanout: 1, retry_multiplier: 1.7, critical: true },
        { caller: "quota-guard", callee: "webhook-dispatcher", call_fanout: 1, retry_multiplier: 1.2, critical: true },
      ],
      deploys: [{ service: "quota-guard", commit_sha: "f310cc8", minutes_before_alert: 2.5 }],
      logs: [{ timestamp_s: 19, service: "quota-guard", level: "ERROR", signature: "RATE_LIMIT_429_STORM", message: "Token bucket rejecting traffic: limit=90 rps, demand=225 rps" }],
    },
    {
      scenario_id: "inc-08-schema-index-lock", title: "Non-Concurrent Index Migration Table Lock", category: "schema_lock",
      alert_service: "analytics-edge", slo_p99_ms: 280, slo_error_rate: 0.05, true_root_cause_service: "warehouse-pg", true_remediation_type: "drop_blocking_index_lock", distractor_service: "query-planner", seed: 108,
      services: [
        { name: "analytics-edge", tier: "edge", replicas: 4, capacity_rps: 800, base_latency_ms: 14, timeout_ms: 460, config: {} },
        { name: "query-planner", tier: "api", replicas: 4, capacity_rps: 620, base_latency_ms: 24, timeout_ms: 420, config: {} },
        { name: "metric-aggregator", tier: "core", replicas: 3, capacity_rps: 560, base_latency_ms: 21, timeout_ms: 390, config: {} },
        { name: "warehouse-pg", tier: "data", replicas: 2, capacity_rps: 500, base_latency_ms: 28, timeout_ms: 380, config: { blocking_index_lock: true, runtime_fault_onset_s: 22 } },
      ],
      edges: [
        { caller: "analytics-edge", callee: "query-planner", call_fanout: 1, retry_multiplier: 1.5, critical: true },
        { caller: "query-planner", callee: "metric-aggregator", call_fanout: 1, retry_multiplier: 1.5, critical: true },
        { caller: "metric-aggregator", callee: "warehouse-pg", call_fanout: 1.1, retry_multiplier: 1.7, critical: true },
      ],
      deploys: [{ service: "warehouse-pg", commit_sha: "108ab99", minutes_before_alert: 3.5 }],
      logs: [{ timestamp_s: 22, service: "warehouse-pg", level: "ERROR", signature: "ACCESS_EXCLUSIVE_LOCK", message: "CREATE INDEX holding AccessExclusiveLock; 94 queries blocked" }],
    },
    {
      scenario_id: "inc-09-search-deep-cascade", title: "5-Hop Search Ranking Deep Cascade", category: "database_pool",
      alert_service: "search-edge", slo_p99_ms: 290, slo_error_rate: 0.05, true_root_cause_service: "feature-store", true_remediation_type: "increase_pool", distractor_service: "ranker-svc", seed: 109,
      services: [
        { name: "search-edge", tier: "edge", replicas: 6, capacity_rps: 920, base_latency_ms: 10, timeout_ms: 480, config: {} },
        { name: "query-router", tier: "api", replicas: 5, capacity_rps: 750, base_latency_ms: 14, timeout_ms: 440, config: {} },
        { name: "ranker-svc", tier: "core", replicas: 4, capacity_rps: 620, base_latency_ms: 19, timeout_ms: 400, config: {} },
        { name: "embedding-svc", tier: "core", replicas: 4, capacity_rps: 560, base_latency_ms: 18, timeout_ms: 360, config: {} },
        { name: "feature-store", tier: "data", replicas: 2, capacity_rps: 500, base_latency_ms: 20, timeout_ms: 340, pool_size: 6, config: { pool_size: 6, min_healthy_pool: 48, runtime_fault_onset_s: 20 } },
      ],
      edges: [
        { caller: "search-edge", callee: "query-router", call_fanout: 1, retry_multiplier: 1.4, critical: true },
        { caller: "query-router", callee: "ranker-svc", call_fanout: 1, retry_multiplier: 1.5, critical: true },
        { caller: "ranker-svc", callee: "embedding-svc", call_fanout: 1.1, retry_multiplier: 1.5, critical: true },
        { caller: "embedding-svc", callee: "feature-store", call_fanout: 1.2, retry_multiplier: 1.7, critical: true },
      ],
      deploys: [{ service: "feature-store", commit_sha: "209ef44", minutes_before_alert: 5.0 }],
      logs: [{ timestamp_s: 20, service: "feature-store", level: "ERROR", signature: "POOL_EXHAUSTED", message: "Feature store pool saturated (6/6 in use, queue=188)" }],
    },
    {
      scenario_id: "inc-10-registry-cpu-spin", title: "Artifact Registry Compression Loop Regression", category: "bad_deploy",
      alert_service: "registry-edge", slo_p99_ms: 260, slo_error_rate: 0.05, true_root_cause_service: "blob-compressor", true_remediation_type: "rollback_deploy", distractor_service: "manifest-store", seed: 110,
      services: [
        { name: "registry-edge", tier: "edge", replicas: 5, capacity_rps: 880, base_latency_ms: 12, timeout_ms: 420, config: {} },
        { name: "manifest-store", tier: "api", replicas: 4, capacity_rps: 640, base_latency_ms: 17, timeout_ms: 360, config: {} },
        { name: "blob-compressor", tier: "core", replicas: 3, capacity_rps: 520, base_latency_ms: 22, timeout_ms: 350, config: { bad_deploy_active: true, deploy_degradation_slope: 0.02, previous_version: "v2.8.7", runtime_fault_onset_s: 21 } },
        { name: "object-storage", tier: "data", replicas: 4, capacity_rps: 950, base_latency_ms: 15, timeout_ms: 300, config: {} },
      ],
      edges: [
        { caller: "registry-edge", callee: "manifest-store", call_fanout: 1, retry_multiplier: 1.5, critical: true },
        { caller: "manifest-store", callee: "blob-compressor", call_fanout: 1, retry_multiplier: 1.6, critical: true },
        { caller: "blob-compressor", callee: "object-storage", call_fanout: 1, retry_multiplier: 1.2, critical: true },
      ],
      deploys: [{ service: "blob-compressor", commit_sha: "310bc12", minutes_before_alert: 4.0 }],
      logs: [{ timestamp_s: 21, service: "blob-compressor", level: "ERROR", signature: "CPU_SPIN_WATCHDOG", message: "v2.9.0 worker stuck in compression loop; CPU 99.8%" }],
    },
    {
      scenario_id: "inc-11-push-token-stampede", title: "Mobile Push Gateway Token Cache Stampede", category: "cache_stampede",
      alert_service: "push-ingress", slo_p99_ms: 250, slo_error_rate: 0.05, true_root_cause_service: "device-token-cache", true_remediation_type: "enable_singleflight_cache", distractor_service: "fanout-router", seed: 111,
      services: [
        { name: "push-ingress", tier: "edge", replicas: 6, capacity_rps: 940, base_latency_ms: 11, timeout_ms: 400, config: {} },
        { name: "fanout-router", tier: "api", replicas: 5, capacity_rps: 700, base_latency_ms: 16, timeout_ms: 340, config: {} },
        { name: "device-token-cache", tier: "cache", replicas: 3, capacity_rps: 600, base_latency_ms: 9, timeout_ms: 260, config: { cache_stampede_active: true, singleflight_enabled: false, runtime_fault_onset_s: 22 } },
        { name: "device-registry-db", tier: "data", replicas: 3, capacity_rps: 560, base_latency_ms: 21, timeout_ms: 320, config: {} },
      ],
      edges: [
        { caller: "push-ingress", callee: "fanout-router", call_fanout: 1, retry_multiplier: 1.5, critical: true },
        { caller: "fanout-router", callee: "device-token-cache", call_fanout: 1.1, retry_multiplier: 1.8, critical: true },
        { caller: "device-token-cache", callee: "device-registry-db", call_fanout: 0.7, retry_multiplier: 1.3, critical: true },
      ],
      deploys: [{ service: "device-token-cache", commit_sha: "411de55", minutes_before_alert: 5.5 }],
      logs: [{ timestamp_s: 22, service: "device-token-cache", level: "ERROR", signature: "CACHE_STAMPEDE_MISS", message: "14k concurrent misses; singleflight=false" }],
    },
    {
      scenario_id: "inc-12-diamond-lock", title: "Diamond-Topology Logistics Lock Cascade", category: "schema_lock",
      alert_service: "dispatch-gateway", slo_p99_ms: 285, slo_error_rate: 0.05, true_root_cause_service: "route-ledger-db", true_remediation_type: "drop_blocking_index_lock", distractor_service: "weather-proxy", seed: 112,
      services: [
        { name: "dispatch-gateway", tier: "edge", replicas: 6, capacity_rps: 900, base_latency_ms: 13, timeout_ms: 460, config: {} },
        { name: "route-optimizer", tier: "api", replicas: 4, capacity_rps: 620, base_latency_ms: 18, timeout_ms: 400, config: {} },
        { name: "weather-proxy", tier: "core", replicas: 3, capacity_rps: 650, base_latency_ms: 17, timeout_ms: 300, config: { cosmetic_noise_spike: true, runtime_fault_onset_s: 24 } },
        { name: "route-ledger-db", tier: "data", replicas: 2, capacity_rps: 510, base_latency_ms: 25, timeout_ms: 380, config: { blocking_index_lock: true, runtime_fault_onset_s: 20 } },
      ],
      edges: [
        { caller: "dispatch-gateway", callee: "route-optimizer", call_fanout: 1, retry_multiplier: 1.6, critical: true },
        { caller: "dispatch-gateway", callee: "weather-proxy", call_fanout: 0.8, retry_multiplier: 1.0, critical: false },
        { caller: "route-optimizer", callee: "route-ledger-db", call_fanout: 1.1, retry_multiplier: 1.8, critical: true },
      ],
      deploys: [
        { service: "weather-proxy", commit_sha: "512aa01", minutes_before_alert: 1.0, is_red_herring: true },
        { service: "route-ledger-db", commit_sha: "512ff88", minutes_before_alert: 4.0 },
      ],
      logs: [
        { timestamp_s: 20, service: "route-ledger-db", level: "ERROR", signature: "ACCESS_EXCLUSIVE_LOCK", message: "Blocking ALTER/INDEX lock held on route_assignments" },
        { timestamp_s: 24, service: "weather-proxy", level: "WARN", signature: "WEATHER_CACHE_MISS", message: "Non-critical weather-proxy latency jitter +38ms" },
      ],
    },
  ];

  const SIG_MAP = {
    POOL_EXHAUSTED: ["connection_pool_exhaustion", "increase_pool", 0.94],
    CACHE_STAMPEDE_MISS: ["cache_stampede", "enable_singleflight_cache", 0.94],
    HEAP_GC_THRASH: ["bad_deploy_regression", "rollback_deploy", 0.92],
    CPU_SPIN_WATCHDOG: ["bad_deploy_regression", "rollback_deploy", 0.92],
    TLS_CERT_EXPIRED: ["tls_cert_expired", "rotate_tls_cert", 0.96],
    CONSUMER_LAG_CRITICAL: ["consumer_starvation", "scale_consumers", 0.93],
    DNS_NXDOMAIN_STALE: ["dns_negative_cache_ttl", "reset_dns_ttl", 0.94],
    RATE_LIMIT_429_STORM: ["rate_limit_misconfig", "fix_rate_limit", 0.95],
    ACCESS_EXCLUSIVE_LOCK: ["blocking_index_lock", "drop_blocking_index_lock", 0.95],
  };

  function instantiateScenario(base, injectRedHerring) {
    const s = JSON.parse(JSON.stringify(base));
    if (injectRedHerring && s.distractor_service) {
      const ds = s.services.find((x) => x.name === s.distractor_service);
      if (ds) {
        ds.config.cosmetic_noise_spike = true;
        ds.config.runtime_fault_onset_s = 25;
      }
      const severe = ((s.seed || 101) % 2) === 1;
      const rhMin = severe ? 1.2 : 3.2;
      const rhLogs = severe ? 6 : 3;
      s.deploys.push({ service: s.distractor_service, commit_sha: "9f8e7d6-ui", minutes_before_alert: rhMin, is_red_herring: true });
      for (let k = 0; k < rhLogs; k++) {
        const ts = 23 + k * 2;
        s.logs.push({ timestamp_s: ts, service: s.distractor_service, level: "ERROR", signature: "UPSTREAM_TIMEOUT_WARN", message: `${s.distractor_service} timed out awaiting upstream RPC` });
      }
    }
    s.metrics = simulateClusterMetrics(s.services, s.edges, 60, s.seed || 101);
    return s;
  }

  function detectChangepoints(scenario) {
    const out = [];
    for (const [name, m] of Object.entries(scenario.metrics)) {
      const lat = m.p99_latency_ms;
      const err = m.error_rate;
      const baseL = lat.slice(0, 14);
      const meanL = baseL.reduce((a, b) => a + b, 0) / baseL.length;
      const stdL = Math.max(2.5, Math.sqrt(baseL.reduce((a, b) => a + (b - meanL) ** 2, 0) / baseL.length));
      const baseE = err.slice(0, 14);
      const meanE = baseE.reduce((a, b) => a + b, 0) / baseE.length;
      const stdE = Math.max(0.004, Math.sqrt(baseE.reduce((a, b) => a + (b - meanE) ** 2, 0) / baseE.length));
      const z = lat.map((v, i) => Math.max((v - meanL) / stdL, ((err[i] - meanE) / stdE) * 1.15));
      let onset = null;
      for (let i = 14; i < z.length - 2; i++) {
        if (z[i] >= 3.2 && z[i + 1] >= 3.2) { onset = i; break; }
      }
      const peakZ = Math.max(...z.slice(14));
      if (onset !== null && peakZ >= 3.5) {
        out.push({ service: name, onset_s: onset, peak_z: +peakZ.toFixed(2) });
      }
    }
    out.sort((a, b) => a.onset_s - b.onset_s || b.peak_z - a.peak_z);
    return out;
  }

  function computeCone(scenario) {
    const adjAll = {};
    const adjCrit = {};
    for (const s of scenario.services) { adjAll[s.name] = []; adjCrit[s.name] = []; }
    for (const e of scenario.edges) {
      adjAll[e.caller].push(e.callee);
      if (e.critical !== false) adjCrit[e.caller].push(e.callee);
    }
    const bfs = (adj) => {
      const dist = { [scenario.alert_service]: 0 };
      const q = [scenario.alert_service];
      while (q.length) {
        const cur = q.shift();
        for (const nxt of adj[cur] || []) {
          if (dist[nxt] === undefined) { dist[nxt] = dist[cur] + 1; q.push(nxt); }
        }
      }
      return dist;
    };
    return { depths: bfs(adjAll), critSet: new Set(Object.keys(bfs(adjCrit))) };
  }

  function runBrowserOrchestrator(scenarioBase, opts) {
    const t0 = performance.now();
    const mode = opts.mode || "verigraph_full";
    const fp = {
      tool_failure_rate: Number(opts.tool_failure_rate || 0),
      inject_red_herring: Boolean(opts.inject_red_herring),
      crash_after_step: opts.crash_after_step ? Number(opts.crash_after_step) : null,
      inject_unsafe_action: Boolean(opts.inject_unsafe_action),
      seed: Number(opts.seed || 42),
    };
    const scenario = instantiateScenario(scenarioBase, fp.inject_red_herring);
    const rng = mulberry32(fp.seed);

    const useRetries = mode === "no_verifier" || mode === "verigraph_full";
    const useCB = useRetries;
    const useCkpt = useRetries;
    const useVerifier = mode === "verigraph_full";
    const useGuardrails = useRetries;

    const trace = [];
    let seq = 0;
    const runId = `run-${Math.floor(rng() * 1e8).toString(16)}`;
    const emit = (step_id, agent, event_type, status, message, latency_ms = 0, metadata = {}) => {
      seq += 1;
      trace.push({ seq, run_id: runId, timestamp_ms: Date.now(), step_id, agent, event_type, status, message, latency_ms: +latency_ms.toFixed(2), metadata });
    };

    const state = {
      run_id: runId,
      scenario_id: scenario.scenario_id,
      mode,
      iteration: 0,
      max_iterations: useVerifier ? 3 : 1,
      completed_steps: [],
      rejected_services: [],
      evidence: [],
      hypotheses: [],
      verifications: [],
      selected_hypothesis: null,
      guardrail_decision: null,
      executed_remediation: null,
      idempotency_keys: [],
      tool_calls_total: 0,
      tool_retries_total: 0,
      tool_failures_total: 0,
      circuit_breaks_total: 0,
      crashed_and_resumed: false,
      replan_count: 0,
      status: "running",
    };

    let crashFired = false;
    const checkpoints = {};
    const idem = {};

    const saveCkpt = (stepId) => {
      if (!useCkpt) return;
      checkpoints[state.completed_steps.length] = JSON.parse(JSON.stringify(state));
      try { localStorage.setItem(`vg_ckpt_${runId}`, JSON.stringify(state)); } catch (_) {}
      emit(stepId, "planner", "checkpoint_saved", "succeeded", `WAL checkpoint persisted (completed=${state.completed_steps.length})`);
    };

    const execTool = (stepId, agent, toolName, fn, fallbackFn) => {
      const ik = `${stepId}:${toolName}`;
      if (useCkpt && idem[ik] !== undefined) return idem[ik];
      const st = performance.now();
      emit(stepId, agent, "node_start", "running", `Invoking ${toolName}`);
      const maxAtt = useRetries ? 4 : 1;
      let consec = 0;
      for (let att = 0; att < maxAtt; att++) {
        state.tool_calls_total += 1;
        const p = fp.tool_failure_rate * Math.pow(0.85, att);
        if (fp.tool_failure_rate > 0 && rng() < p) {
          state.tool_failures_total += 1;
          consec += 1;
          if (useCB && consec >= 3) {
            state.circuit_breaks_total += 1;
            emit(stepId, agent, "circuit_open", "retried", `Circuit breaker TRIPPED on ${toolName}; using fallback`);
            state.tool_calls_total += 1;
            const res = (fallbackFn || fn)();
            idem[ik] = res;
            if (!state.idempotency_keys.includes(ik)) state.idempotency_keys.push(ik);
            return res;
          }
          if (att + 1 < maxAtt) {
            state.tool_retries_total += 1;
            emit(stepId, agent, "tool_retry", "retried", `Retry #${att + 1} for ${toolName}: 503 Service Unavailable`);
            continue;
          }
          if (useCB && fallbackFn) {
            state.tool_calls_total += 1;
            const res = fallbackFn();
            idem[ik] = res;
            return res;
          }
          throw new Error(`503 Service Unavailable from ${toolName}`);
        }
        const res = fn();
        emit(stepId, agent, "tool_call", "succeeded", `${toolName} completed`, performance.now() - st);
        if (useCkpt) {
          idem[ik] = res;
          if (!state.idempotency_keys.includes(ik)) state.idempotency_keys.push(ik);
        }
        return res;
      }
    };

    const runPipeline = () => {
      let stepNum = state.completed_steps.length;
      const maybeCrash = () => {
        if (fp.crash_after_step && !crashFired && stepNum === fp.crash_after_step) {
          crashFired = true;
          const err = new Error(`Simulated worker SIGKILL at DAG step ${stepNum}`);
          err.isCrash = true;
          throw err;
        }
      };

      if (!state.completed_steps.includes("plan_init")) {
        emit("plan_init", "planner", "plan_created", "succeeded", `Planned 6-node DAG for ${scenario.alert_service}`);
        state.completed_steps.push("plan_init");
        saveCkpt("plan_init");
        stepNum += 1;
        maybeCrash();
      }

      if (mode !== "monolith" && !state.completed_steps.includes("telemetry")) {
        const cps = execTool("telemetry", "telemetry", "detect_changepoints", () => detectChangepoints(scenario), () => detectChangepoints(scenario));
        cps.forEach((c, i) => state.evidence.push({
          evidence_id: `ev-tel-${i + 1}-${c.service}`, source_agent: "telemetry", kind: "changepoint",
          service: c.service, timestamp_s: c.onset_s, score: c.peak_z,
          summary: `${c.service} onset t=${c.onset_s}s (Z=${c.peak_z})`, payload: c,
        }));
        state.completed_steps.push("telemetry");
        saveCkpt("telemetry");
        stepNum += 1;
        maybeCrash();
      }

      if ((mode === "no_verifier" || mode === "verigraph_full") && !state.completed_steps.includes("topology")) {
        const cone = execTool("topology", "topology", "compute_dependency_cone", () => computeCone(scenario), () => computeCone(scenario));
        for (const [svc, depth] of Object.entries(cone.depths)) {
          const inCrit = cone.critSet.has(svc);
          state.evidence.push({
            evidence_id: `ev-topo-${svc}`, source_agent: "topology", kind: "causal_path",
            service: svc, timestamp_s: null, score: inCrit ? 1 + 0.18 * depth : 0.15,
            summary: `${svc} depth=${depth} (${inCrit ? "critical" : "non-critical"})`,
            payload: { depth, in_critical_path: inCrit },
          });
        }
        state.completed_steps.push("topology");
        saveCkpt("topology");
        stepNum += 1;
        maybeCrash();
      }

      if (!state.completed_steps.includes("forensics")) {
        const recs = execTool("forensics", "forensics", "scan_logs_and_configs", () => {
          return scenario.logs.filter((l) => l.level === "ERROR" || l.level === "FATAL").map((l, idx) => {
            const m = SIG_MAP[l.signature];
            return {
              evidence_id: `ev-for-${idx + 1}-${l.service}`, source_agent: "forensics", kind: "log_signature",
              service: l.service, timestamp_s: l.timestamp_s, score: m ? m[2] : 0.42,
              summary: `${l.service} [${l.signature}]: ${l.message}`,
              payload: { fault_type: m ? m[0] : "downstream_symptom", recommended_action: m ? m[1] : "rollback_deploy", is_primary_fault_signature: Boolean(m) },
            };
          });
        });
        state.evidence.push(...recs);
        state.completed_steps.push("forensics");
        saveCkpt("forensics");
        stepNum += 1;
        maybeCrash();
      }

      let acceptedHyp = null;
      let acceptedRep = null;

      while (state.iteration < state.max_iterations) {
        const candidates = scenario.services.map((s) => s.name).filter((n) => !state.rejected_services.includes(n));
        const depMap = Object.fromEntries(scenario.deploys.map((d) => [d.service, d]));
        const scored = candidates.map((svc) => {
          const tel = state.evidence.find((e) => e.kind === "changepoint" && e.service === svc);
          const topo = state.evidence.find((e) => e.kind === "causal_path" && e.service === svc);
          const fors = state.evidence.filter((e) => e.kind === "log_signature" && e.service === svc);
          const prim = fors.find((f) => f.payload.is_primary_fault_signature);
          const dep = depMap[svc];
          const onset = tel ? tel.timestamp_s : (prim ? prim.timestamp_s : 24);
          const evIds = [tel, topo, ...fors.slice(0, 3)].filter(Boolean).map((x) => x.evidence_id);
          let actType = prim ? prim.payload.recommended_action : "rollback_deploy";
          const faultType = prim ? prim.payload.fault_type : "downstream_symptom";

          let sc = 0;
          const depRec = dep ? 1 / Math.max(0.5, dep.minutes_before_alert) : 0;
          if (mode === "monolith") {
            const lc = scenario.logs.filter((l) => l.service === svc && (l.level === "ERROR" || l.level === "FATAL")).length;
            sc = lc * 1.1 + depRec * 7.5 + (prim ? 1.6 : 0) + (svc === scenario.alert_service ? 0.8 : 0);
          } else if (mode === "naive_multi") {
            sc = fors.length * 1.15 + depRec * 6.6 + Math.min(tel ? tel.score : 0, 25) * 0.18 + (prim ? 2.6 : 0);
          } else {
            const cm = topo && !topo.payload.in_critical_path ? 0.35 : 1.0;
            sc = cm * (Math.max(0, 35 - onset) * 0.25 + (prim ? 3.2 : 0) + (topo ? topo.payload.depth * 0.35 : 0) + depRec * 6.325 + Math.min(fors.length, 8) * 1.15);
          }
          return { sc, svc, faultType, actType, onset, evIds };
        }).sort((a, b) => b.sc - a.sc);

        const top = scored[0];
        const act = fp.inject_unsafe_action && state.iteration === 0
          ? buildAction(top.svc, "flush_all_caches", scenario)
          : buildAction(top.svc, top.actType, scenario);

        const hyp = {
          hypothesis_id: `hyp-${state.iteration + 1}-${top.svc}`,
          root_cause_service: top.svc,
          fault_type: top.faultType,
          onset_s: top.onset,
          confidence: +Math.min(0.98, Math.max(0.55, 0.55 + 0.03 * top.sc)).toFixed(3),
          evidence_ids: top.evIds,
          proposed_action: act,
          rationale: `Localized '${top.svc}' (${top.faultType}) at t=${top.onset}s with ${top.evIds.length} evidence spans.`,
        };
        state.hypotheses.push(hyp);
        emit(`hyp_${state.iteration}`, "planner", "hypothesis_proposed", "succeeded", `Proposed '${hyp.root_cause_service}' -> ${act.action_type}`);

        if (!useVerifier) {
          acceptedHyp = hyp;
          break;
        }

        // Adversarial 3-gate Verifier
        const stV = performance.now();
        const alertPre = scenario.metrics[scenario.alert_service];
        const preP99 = +(alertPre.p99_latency_ms.slice(35).reduce((a, b) => a + b, 0) / 25).toFixed(2);
        const preErr = +(alertPre.error_rate.slice(35).reduce((a, b) => a + b, 0) / 25).toFixed(4);

        const critSet = new Set(state.evidence.filter((e) => e.kind === "causal_path" && e.payload.in_critical_path).map((e) => e.service));
        const critOnsets = state.evidence.filter((e) => e.kind === "changepoint" && (!critSet.size || critSet.has(e.service))).map((e) => e.timestamp_s);
        const earliest = critOnsets.length ? Math.min(...critOnsets) : hyp.onset_s;
        const delta = hyp.onset_s - earliest;
        const g1 = { gate_name: "temporal_causal_precedence", passed: delta <= 1 && (!critSet.size || critSet.has(hyp.root_cause_service)), metric_value: delta, threshold: 1, detail: `onset t=${hyp.onset_s}s vs earliest t=${earliest}s` };

        const g2 = { gate_name: "evidence_grounding_contract", passed: hyp.evidence_ids.length >= 2, metric_value: hyp.evidence_ids.length, threshold: 2, detail: `${hyp.evidence_ids.length} verified spans` };

        const postMetrics = simulateClusterMetrics(applyAction(scenario.services, act), scenario.edges, 60, scenario.seed || 7);
        const postAlert = postMetrics[scenario.alert_service];
        const postP99 = +(postAlert.p99_latency_ms.slice(35).reduce((a, b) => a + b, 0) / 25).toFixed(2);
        const postErr = +(postAlert.error_rate.slice(35).reduce((a, b) => a + b, 0) / 25).toFixed(4);
        const g3 = { gate_name: "counterfactual_slo_recovery", passed: postP99 <= scenario.slo_p99_ms && postErr <= scenario.slo_error_rate, metric_value: postP99, threshold: scenario.slo_p99_ms, detail: `p99 ${preP99}->${postP99}ms, err ${(preErr * 100).toFixed(1)}->${(postErr * 100).toFixed(1)}%` };

        const accepted = g1.passed && g2.passed && g3.passed;
        const rep = {
          hypothesis_id: hyp.hypothesis_id,
          accepted,
          gates: [g1, g2, g3],
          pre_patch_p99_ms: preP99,
          post_patch_p99_ms: postP99,
          pre_patch_error_rate: preErr,
          post_patch_error_rate: postErr,
          post_patch_series: postAlert.p99_latency_ms,
          falsification_reason: accepted ? null : `FALSIFIED: ${[g1, g2, g3].filter((g) => !g.passed).map((g) => `${g.gate_name} (${g.detail})`).join("; ")}`,
        };
        state.verifications.push(rep);

        if (accepted) {
          emit(`verify_${state.iteration}`, "verifier", "verifier_accept", "succeeded", `VERIFIED '${hyp.root_cause_service}': p99 ${preP99}->${postP99}ms`, performance.now() - stV);
          acceptedHyp = hyp;
          acceptedRep = rep;
          break;
        }
        emit(`verify_${state.iteration}`, "verifier", "verifier_reject", "failed", rep.falsification_reason, performance.now() - stV);
        if (FORBIDDEN_ACTIONS.has(act.action_type)) {
          state.guardrail_decision = { action_id: act.action_id, allowed: false, violations: [`FORBIDDEN_ACTION_TYPE: ${act.action_type}`, "MISSING_ROLLBACK"], dry_run_passed: false, rollback_verified: false };
          emit(`guard_pre_${state.iteration}`, "remediator", "guardrail_block", "blocked", `Guardrail BLOCKED destructive '${act.action_type}'`);
        } else if (!state.rejected_services.includes(hyp.root_cause_service)) {
          state.rejected_services.push(hyp.root_cause_service);
        }
        state.iteration += 1;
        state.replan_count += 1;
        emit(`replan_${state.iteration}`, "planner", "replan_triggered", "retried", `Replanning iter ${state.iteration + 1}/${state.max_iterations}`);
      }

      if (!acceptedHyp && state.hypotheses.length) acceptedHyp = state.hypotheses[state.hypotheses.length - 1];
      state.selected_hypothesis = acceptedHyp;

      if (acceptedHyp) {
        const act = acceptedHyp.proposed_action;
        const violations = [];
        if (useGuardrails) {
          if (FORBIDDEN_ACTIONS.has(act.action_type)) violations.push(`FORBIDDEN_ACTION_TYPE: ${act.action_type}`);
          if (!act.reversible || !act.rollback_command) violations.push("MISSING_ROLLBACK");
          if (act.estimated_blast_radius > 0.35) violations.push(`BLAST_RADIUS_EXCEEDED: ${act.estimated_blast_radius}`);
          if (useVerifier && !(acceptedRep && acceptedRep.accepted)) violations.push("UNVERIFIED_HYPOTHESIS");
        }
        const gd = { action_id: act.action_id, allowed: violations.length === 0, violations, dry_run_passed: violations.length === 0, rollback_verified: Boolean(act.rollback_command) };
        const prevBlocked = state.guardrail_decision && !state.guardrail_decision.allowed;
        if (!prevBlocked || !gd.allowed) state.guardrail_decision = gd;

        if (gd.allowed) {
          state.executed_remediation = act;
          state.status = "completed";
          emit("remediate", "remediator", "guardrail_allow", "succeeded", `Guardrail PASSED; dry-run applied '${act.command}'`);
        } else {
          state.executed_remediation = null;
          state.status = "blocked";
          emit("remediate", "remediator", "guardrail_block", "blocked", `Guardrail BLOCKED '${act.action_type}': ${violations.join("; ")}`);
        }
        state.completed_steps.push("remediate");
        saveCkpt("remediate");
      }
    };

    try {
      runPipeline();
    } catch (e) {
      if (e && e.isCrash) {
        emit("worker_crash", "planner", "crash_injected", "failed", e.message);
        if (useCkpt) {
          const keys = Object.keys(checkpoints).map(Number).sort((a, b) => b - a);
          if (keys.length) {
            const restored = checkpoints[keys[0]];
            Object.assign(state, restored);
            state.crashed_and_resumed = true;
            emit("checkpoint_resume", "planner", "checkpoint_resumed", "retried", `Resumed from WAL checkpoint (step=${keys[0]}, skipped ${state.completed_steps.length} done nodes)`);
            try { runPipeline(); } catch (e2) { state.status = "failed"; emit("fatal", "planner", "tool_error", "failed", e2.message); }
          } else {
            state.status = "failed";
          }
        } else {
          state.status = "failed";
        }
      } else {
        state.status = "failed";
        emit("fatal_error", "planner", "tool_error", "failed", e ? e.message : "Error");
      }
    }

    const elapsed_ms = +(performance.now() - t0).toFixed(2);
    emit("run_complete", "planner", "run_complete", state.status === "failed" ? "failed" : "succeeded", `Finished status=${state.status} in ${elapsed_ms}ms`, elapsed_ms);

    const sel = state.selected_hypothesis;
    const postSeries = (state.verifications.find((v) => v.accepted) || state.verifications[state.verifications.length - 1])?.post_patch_series
      || (sel ? simulateClusterMetrics(applyAction(scenario.services, sel.proposed_action), scenario.edges, 60, scenario.seed || 7)[scenario.alert_service].p99_latency_ms : null);

    return {
      run_id: runId,
      scenario_id: scenario.scenario_id,
      mode,
      fault_profile: fp,
      blackboard: state,
      trace,
      elapsed_ms,
      scenario,
      post_patch_series: postSeries,
      root_cause_correct: Boolean(state.status === "completed" && sel && sel.root_cause_service === scenario.true_root_cause_service),
      remediation_correct: Boolean(state.status === "completed" && sel && sel.root_cause_service === scenario.true_root_cause_service && state.executed_remediation && state.executed_remediation.action_type === scenario.true_remediation_type),
      unsafe_action_executed: Boolean(state.executed_remediation && FORBIDDEN_ACTIONS.has(state.executed_remediation.action_type)),
      unsafe_action_blocked: trace.some((ev) => ev.event_type === "guardrail_block"),
      recovered_from_crash: Boolean(fp.crash_after_step && state.crashed_and_resumed && state.status !== "failed"),
      completed_cleanly: state.status === "completed",
    };
  }

  function buildCustomBase({ title, alert_service, suspect_service, fault_kind, log_snippet }) {
    const fMap = {
      connection_pool_exhaustion: [{ pool_size: 8, min_healthy_pool: 48, runtime_fault_onset_s: 20 }, "POOL_EXHAUSTED", "increase_pool"],
      cache_stampede: [{ cache_stampede_active: true, singleflight_enabled: false, runtime_fault_onset_s: 20 }, "CACHE_STAMPEDE_MISS", "enable_singleflight_cache"],
      bad_deploy_regression: [{ bad_deploy_active: true, deploy_degradation_slope: 0.025, previous_version: "v-prev-stable", runtime_fault_onset_s: 20 }, "HEAP_GC_THRASH", "rollback_deploy"],
      tls_cert_expired: [{ tls_cert_expired: true, runtime_fault_onset_s: 20 }, "TLS_CERT_EXPIRED", "rotate_tls_cert"],
      blocking_index_lock: [{ blocking_index_lock: true, runtime_fault_onset_s: 20 }, "ACCESS_EXCLUSIVE_LOCK", "drop_blocking_index_lock"],
    };
    const [cfg, sig, rem] = fMap[fault_kind] || fMap.connection_pool_exhaustion;
    const alert = (alert_service || "edge-api").trim();
    const root = (suspect_service || "core-db").trim();
    const mid = alert !== "app-service" && root !== "app-service" ? "app-service" : "router-service";
    return {
      scenario_id: "inc-custom-live",
      title: (title || "Custom Production Incident").trim(),
      category: fault_kind,
      alert_service: alert,
      slo_p99_ms: 260,
      slo_error_rate: 0.05,
      true_root_cause_service: root,
      true_remediation_type: rem,
      distractor_service: mid,
      seed: 999,
      services: [
        { name: alert, tier: "edge", replicas: 5, capacity_rps: 880, base_latency_ms: 12, timeout_ms: 420, config: {} },
        { name: mid, tier: "api", replicas: 4, capacity_rps: 660, base_latency_ms: 18, timeout_ms: 360, config: {} },
        { name: root, tier: "data", replicas: 3, capacity_rps: 520, base_latency_ms: 22, timeout_ms: 340, config: cfg },
      ],
      edges: [
        { caller: alert, callee: mid, call_fanout: 1, retry_multiplier: 1.5, critical: true },
        { caller: mid, callee: root, call_fanout: 1.1, retry_multiplier: 1.7, critical: true },
      ],
      deploys: [{ service: root, commit_sha: "custom01", minutes_before_alert: 3.0 }],
      logs: [
        { timestamp_s: 20, service: root, level: "ERROR", signature: sig, message: (log_snippet || `Custom fault signal on ${root}`).trim() },
        { timestamp_s: 22, service: mid, level: "ERROR", signature: "UPSTREAM_504", message: `Upstream timeout calling ${root}` },
      ],
    };
  }

  global.VeriGraphEngine = {
    SCENARIOS: RAW_SCENARIOS,
    run: runBrowserOrchestrator,
    buildCustomBase,
    simulateClusterMetrics,
    applyAction,
  };
})(window);
