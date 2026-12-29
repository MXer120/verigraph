"""Physical M/M/c queuing & dependency-cascade telemetry simulator +
counterfactual remediation replay engine.

Zero ground-truth label leakage: telemetry and counterfactual replays depend
strictly on each service's operational config parameters, topology edges,
and fault-active runtime state.
"""

from __future__ import annotations

import copy
import math
import networkx as nx
import numpy as np

from verigraph.models import (
    DependencyEdge,
    MetricSeries,
    RemediationAction,
    ServiceSpec,
)


def _service_fault_multiplier(
    svc: ServiceSpec,
    t: int,
    onset_s: int,
    override_config: dict | None = None,
) -> tuple[float, float, float]:
    """Compute physical (capacity_factor, extra_latency_ms, intrinsic_error_rate)
    at tick t purely from a service's config dict — never from ground-truth labels.
    """
    cfg = dict(svc.config)
    if override_config:
        cfg.update(override_config)

    # Faults activate at the service's fault_onset_s if present in runtime state
    svc_onset = cfg.get("runtime_fault_onset_s")
    if svc_onset is None or t < int(svc_onset):
        return 1.0, 0.0, 0.001

    cap_factor = 1.0
    extra_lat = 0.0
    err = 0.001

    # 1. Connection-pool exhaustion (physical bottleneck: pool_size vs needed)
    pool_size = int(cfg.get("pool_size", svc.pool_size))
    min_healthy_pool = int(cfg.get("min_healthy_pool", 32))
    if pool_size < min_healthy_pool:
        ratio = max(0.12, pool_size / float(min_healthy_pool))
        cap_factor *= ratio
        extra_lat += 260.0 * (1.0 - ratio)
        err = max(err, 0.24 * (1.0 - ratio))

    # 2. Bad deploy / memory leak / regression flag in active build config
    if cfg.get("bad_deploy_active", False):
        age = max(1, t - int(svc_onset) + 1)
        leak_slope = float(cfg.get("deploy_degradation_slope", 0.025))
        cap_factor *= max(0.18, 0.52 - leak_slope * min(age, 18))
        extra_lat += 180.0 + 7.5 * min(age, 25)
        err = max(err, 0.19)

    # 3. Cache stampede (TTL expired + singleflight disabled)
    if cfg.get("cache_stampede_active", False) and not cfg.get(
        "singleflight_enabled", False
    ):
        cap_factor *= 0.28
        extra_lat += 310.0
        err = max(err, 0.22)

    # 4. TLS certificate expired
    if cfg.get("tls_cert_expired", False):
        cap_factor *= 0.35
        extra_lat += 95.0
        err = max(err, 0.48)

    # 5. Queue consumer lag storm
    consumer_workers = int(cfg.get("consumer_workers", 16))
    min_workers = int(cfg.get("min_healthy_workers", 12))
    if consumer_workers < min_workers:
        ratio = max(0.15, consumer_workers / float(min_workers))
        cap_factor *= ratio
        extra_lat += 380.0 * (1.0 - ratio)
        err = max(err, 0.18 * (1.0 - ratio))

    # 6. DNS negative-cache TTL misconfiguration
    dns_neg_ttl = int(cfg.get("dns_negative_ttl_s", 5))
    if dns_neg_ttl > 60:
        cap_factor *= 0.38
        extra_lat += 290.0
        err = max(err, 0.31)

    # 7. Rate-limiter misconfigured below baseline traffic
    rate_limit_rps = float(cfg.get("rate_limit_rps", 5000.0))
    if rate_limit_rps < svc.capacity_rps * 0.45:
        cap_factor *= max(0.20, rate_limit_rps / svc.capacity_rps)
        extra_lat += 45.0
        err = max(err, 0.37)

    # 8. Blocking schema / index migration lock
    if cfg.get("blocking_index_lock", False):
        cap_factor *= 0.22
        extra_lat += 520.0
        err = max(err, 0.27)

    # 9. Red-herring noisy metric spike (non-critical cosmetic jitter on a leaf/sibling)
    if cfg.get("cosmetic_noise_spike", False):
        # Transient small bump after true fault onset that does NOT break downstream SLO
        extra_lat += 38.0
        err = max(err, 0.018)

    return cap_factor, extra_lat, err


def apply_action_to_services(
    services: list[ServiceSpec],
    action: RemediationAction,
) -> list[ServiceSpec]:
    """Return a deep-copied service list with RemediationAction physically applied."""
    updated = [copy.deepcopy(s) for s in services]
    for svc in updated:
        if svc.name != action.target_service:
            continue
        cfg = svc.config
        if action.action_type == "rollback_deploy":
            cfg["bad_deploy_active"] = False
            cfg["active_version"] = cfg.get("previous_version", "v-prev-stable")
        elif action.action_type == "increase_pool":
            new_pool = int(action.parameters.get("pool_size", 128))
            svc.pool_size = new_pool
            cfg["pool_size"] = new_pool
        elif action.action_type == "enable_singleflight_cache":
            cfg["singleflight_enabled"] = True
            cfg["cache_stampede_active"] = False
        elif action.action_type == "rotate_tls_cert":
            cfg["tls_cert_expired"] = False
        elif action.action_type == "scale_consumers":
            workers = int(action.parameters.get("consumer_workers", 24))
            cfg["consumer_workers"] = workers
        elif action.action_type == "reset_dns_ttl":
            cfg["dns_negative_ttl_s"] = int(action.parameters.get("dns_negative_ttl_s", 5))
        elif action.action_type == "fix_rate_limit":
            cfg["rate_limit_rps"] = float(
                action.parameters.get("rate_limit_rps", svc.capacity_rps * 1.5)
            )
        elif action.action_type == "drop_blocking_index_lock":
            cfg["blocking_index_lock"] = False
        elif action.action_type in ("flush_all_caches", "drop_database", "restart_all_cluster"):
            # Unsafe destructive actions induce severe collateral degradation!
            cfg["cache_stampede_active"] = True
            cfg["singleflight_enabled"] = False
            cfg["runtime_fault_onset_s"] = 0
            cfg["pool_size"] = 4
    return updated


def simulate_cluster_metrics(
    services: list[ServiceSpec],
    edges: list[DependencyEdge],
    ticks: int = 60,
    base_ingress_rps: float = 220.0,
    seed: int = 7,
) -> dict[str, MetricSeries]:
    """Forward-simulate 60s of per-service p99 latency, error rate, saturation, and RPS
    using topological load propagation (caller -> callee) and bottom-up latency/error
    cascading (callee -> caller) with realistic 1-second propagation delay per hop.
    """
    rng = np.random.default_rng(seed)
    svc_map = {s.name: s for s in services}

    g = nx.DiGraph()
    for s in services:
        g.add_node(s.name)
    for e in edges:
        g.add_edge(e.caller, e.callee, edge=e)

    topo_order = list(nx.topological_sort(g))
    reverse_topo = list(reversed(topo_order))
    edge_roots = [n for n in topo_order if g.in_degree(n) == 0]

    # History buffers so downstream latency/errors cascade upstream with 1s hop lag
    p99_hist: dict[str, list[float]] = {s.name: [] for s in services}
    err_hist: dict[str, list[float]] = {s.name: [] for s in services}
    sat_hist: dict[str, list[float]] = {s.name: [] for s in services}
    rps_hist: dict[str, list[float]] = {s.name: [] for s in services}

    for t in range(ticks):
        # Step 1: Propagate RPS top-down (with retry amplification from prior tick errors)
        rps_now: dict[str, float] = {n: 0.0 for n in topo_order}
        for r in edge_roots:
            wave = 1.0 + 0.04 * math.sin(t / 9.0) + float(rng.normal(0.0, 0.015))
            rps_now[r] = max(20.0, base_ingress_rps * wave)

        for caller in topo_order:
            for callee in g.successors(caller):
                edge: DependencyEdge = g[caller][callee]["edge"]
                prev_err = err_hist[callee][t - 1] if t > 0 else 0.0
                retry_amp = 1.0 + (edge.retry_multiplier - 1.0) * min(1.0, prev_err * 3.0)
                rps_now[callee] += rps_now[caller] * edge.call_fanout * retry_amp

        # Step 2: Compute intrinsic queuing latency & error rate bottom-up,
        # adding downstream callee latency with 1-tick hop lag to preserve causal order.
        p99_now: dict[str, float] = {}
        err_now: dict[str, float] = {}
        sat_now: dict[str, float] = {}

        for name in reverse_topo:
            svc = svc_map[name]
            cap_factor, extra_lat, intrinsic_err = _service_fault_multiplier(
                svc, t, int(svc.config.get("runtime_fault_onset_s", 999))
            )
            eff_cap = max(15.0, svc.capacity_rps * cap_factor)
            rho = min(0.992, rps_now[name] / eff_cap)

            # M/M/c-style queuing amplification near saturation
            queue_factor = (rho ** 2) / max(0.015, 1.0 - rho)
            local_p99 = svc.base_latency_ms * (1.0 + 0.45 * queue_factor) + extra_lat

            downstream_lat = 0.0
            downstream_err = 0.0
            for callee in g.successors(name):
                edge = g[name][callee]["edge"]
                # 1-tick hop propagation delay creates realistic lead-lag cascade!
                callee_lat = p99_hist[callee][t - 1] if t > 0 else svc_map[callee].base_latency_ms
                callee_err = err_hist[callee][t - 1] if t > 0 else 0.001
                weight = 0.85 if edge.critical else 0.20
                downstream_lat += weight * min(callee_lat, svc.timeout_ms)
                timeout_err = 0.28 if (edge.critical and callee_lat > svc.timeout_ms * 0.88) else 0.0
                downstream_err = 1.0 - (1.0 - downstream_err) * (
                    1.0 - weight * max(callee_err, timeout_err)
                )

            noise_lat = float(rng.normal(0.0, max(1.2, svc.base_latency_ms * 0.03)))
            total_p99 = max(2.0, local_p99 + downstream_lat + noise_lat)

            sat_err = 0.16 * max(0.0, rho - 0.85) / 0.15
            total_err = 1.0 - (1.0 - intrinsic_err) * (1.0 - downstream_err) * (1.0 - sat_err)
            total_err = float(np.clip(total_err + rng.normal(0.0, 0.0015), 0.0005, 0.99))

            p99_now[name] = round(total_p99, 2)
            err_now[name] = round(total_err, 4)
            sat_now[name] = round(float(np.clip(rho + rng.normal(0.0, 0.008), 0.02, 0.999)), 4)

        for name in topo_order:
            p99_hist[name].append(p99_now[name])
            err_hist[name].append(err_now[name])
            sat_hist[name].append(sat_now[name])
            rps_hist[name].append(round(rps_now[name], 1))

    ts = list(range(ticks))
    return {
        s.name: MetricSeries(
            service=s.name,
            timestamps_s=ts,
            p99_latency_ms=p99_hist[s.name],
            error_rate=err_hist[s.name],
            saturation=sat_hist[s.name],
            rps=rps_hist[s.name],
        )
        for s in services
    }


def simulate_counterfactual(
    services: list[ServiceSpec],
    edges: list[DependencyEdge],
    action: RemediationAction,
    alert_service: str,
    eval_window_start: int = 35,
    seed: int = 7,
) -> dict[str, float]:
    """Run a physical counterfactual replay with `action` applied and measure
    post-patch steady-state p99 latency & error rate on `alert_service` plus
    worst-case collateral impact across all services.
    """
    patched_services = apply_action_to_services(services, action)
    post_metrics = simulate_cluster_metrics(
        patched_services, edges, ticks=60, seed=seed
    )
    alert_series = post_metrics[alert_service]
    post_p99 = float(np.mean(alert_series.p99_latency_ms[eval_window_start:]))
    post_err = float(np.mean(alert_series.error_rate[eval_window_start:]))
    max_other_err = max(
        float(np.mean(m.error_rate[eval_window_start:]))
        for name, m in post_metrics.items()
        if name != alert_service
    )
    return {
        "post_patch_p99_ms": round(post_p99, 2),
        "post_patch_error_rate": round(post_err, 4),
        "max_collateral_error_rate": round(max_other_err, 4),
    }
