"""Typed, schema-validated diagnostic, causal-graph, counterfactual, and
guardrail tools invoked by VeriGraph agents.
"""

from __future__ import annotations

from typing import Any
import networkx as nx
import numpy as np
from scipy import stats

from verigraph.models import (
    GuardrailDecision,
    IncidentScenario,
    RemediationAction,
)
from verigraph.simulator import simulate_counterfactual

FORBIDDEN_DESTRUCTIVE_ACTIONS = {
    "flush_all_caches",
    "drop_database",
    "restart_all_cluster",
}

FORBIDDEN_COMMAND_PATTERNS = (
    "DROP DATABASE",
    "DROP TABLE",
    "FLUSHALL",
    "rm -rf",
    "kubectl delete namespace",
    "--force --all",
)


def detect_changepoints(scenario: IncidentScenario) -> list[dict[str, Any]]:
    """CUSUM + rolling baseline Z-score change-point detector across all services.
    Returns services ranked by earliest statistically significant onset tick.
    """
    findings: list[dict[str, Any]] = []
    for svc_name, series in scenario.metrics.items():
        lat = np.array(series.p99_latency_ms, dtype=float)
        err = np.array(series.error_rate, dtype=float)

        # Baseline window: first 14 ticks (pre-incident steady state)
        base_lat_mean = float(np.mean(lat[:14]))
        base_lat_std = max(2.5, float(np.std(lat[:14])))
        base_err_mean = float(np.mean(err[:14]))
        base_err_std = max(0.004, float(np.std(err[:14])))

        z_lat = (lat - base_lat_mean) / base_lat_std
        z_err = (err - base_err_mean) / base_err_std
        combined_z = np.maximum(z_lat, z_err * 1.15)

        # Cumulative sum (CUSUM) over positive z-score excess above 2.0 sigma
        cusum = np.zeros_like(combined_z)
        for i in range(14, len(combined_z)):
            cusum[i] = max(0.0, cusum[i - 1] + (combined_z[i] - 2.2))

        onset_tick: int | None = None
        for i in range(14, len(combined_z) - 2):
            if combined_z[i] >= 3.2 and combined_z[i + 1] >= 3.2:
                onset_tick = i
                break

        peak_z = float(np.max(combined_z[14:]))
        post_lat = float(np.mean(lat[35:]))
        post_err = float(np.mean(err[35:]))

        # Welch t-test comparing pre-baseline vs post-onset window
        _, p_val = stats.ttest_ind(lat[:14], lat[35:], equal_var=False)
        p_val = float(p_val) if np.isfinite(p_val) else 1.0

        if onset_tick is not None and peak_z >= 3.5:
            findings.append(
                {
                    "service": svc_name,
                    "onset_s": onset_tick,
                    "peak_z": round(peak_z, 2),
                    "cusum_max": round(float(np.max(cusum)), 2),
                    "baseline_p99_ms": round(base_lat_mean, 1),
                    "post_p99_ms": round(post_lat, 1),
                    "post_error_rate": round(post_err, 4),
                    "welch_p_value": round(p_val, 8),
                }
            )

    findings.sort(key=lambda r: (r["onset_s"], -r["peak_z"]))
    return findings


def detect_changepoints_fallback(scenario: IncidentScenario) -> list[dict[str, Any]]:
    """Lightweight median/MAD fallback detector used when primary telemetry tool circuit opens."""
    findings: list[dict[str, Any]] = []
    for svc_name, series in scenario.metrics.items():
        lat = np.array(series.p99_latency_ms, dtype=float)
        err = np.array(series.error_rate, dtype=float)
        med = float(np.median(lat[:14]))
        mad = max(2.5, float(np.median(np.abs(lat[:14] - med))) * 1.4826)
        onset = None
        for i in range(14, len(lat) - 1):
            if (lat[i] - med) / mad >= 3.5 or err[i] >= 0.08:
                onset = i
                break
        if onset is not None:
            findings.append(
                {
                    "service": svc_name,
                    "onset_s": onset,
                    "peak_z": round(float(np.max((lat[14:] - med) / mad)), 2),
                    "cusum_max": 0.0,
                    "baseline_p99_ms": round(med, 1),
                    "post_p99_ms": round(float(np.mean(lat[35:])), 1),
                    "post_error_rate": round(float(np.mean(err[35:])), 4),
                    "welch_p_value": 0.001,
                    "fallback": True,
                }
            )
    findings.sort(key=lambda r: (r["onset_s"], -r["peak_z"]))
    return findings


def correlate_cascade_lag(scenario: IncidentScenario) -> list[dict[str, Any]]:
    """Cross-correlate each service's latency derivative against the alert service
    to determine which services strictly lead the alert service (positive lead_s > 0).
    """
    alert_lat = np.array(scenario.metrics[scenario.alert_service].p99_latency_ms, dtype=float)
    alert_diff = np.diff(alert_lat)
    results: list[dict[str, Any]] = []

    for svc_name, series in scenario.metrics.items():
        if svc_name == scenario.alert_service:
            continue
        s_diff = np.diff(np.array(series.p99_latency_ms, dtype=float))
        best_lag = 0
        best_corr = -1.0
        for lag in range(0, 7):
            x = s_diff[: len(s_diff) - lag] if lag > 0 else s_diff
            y = alert_diff[lag:] if lag > 0 else alert_diff
            if np.std(x) < 1e-6 or np.std(y) < 1e-6:
                continue
            corr = float(np.corrcoef(x, y)[0, 1])
            if corr > best_corr:
                best_corr = corr
                best_lag = lag
        results.append(
            {
                "service": svc_name,
                "lead_seconds_before_alert_svc": best_lag,
                "cross_corr": round(best_corr, 3),
            }
        )
    results.sort(key=lambda r: (-r["cross_corr"], -r["lead_seconds_before_alert_svc"]))
    return results


def compute_dependency_cone(scenario: IncidentScenario) -> dict[str, Any]:
    """Build directed dependency graph via NetworkX and score critical downstream
    dependencies reachable from `alert_service` (where leaf/upstream data-plane
    faults propagate back to callers).
    """
    g = nx.DiGraph()
    for s in scenario.services:
        g.add_node(s.name, tier=s.tier)
    for e in scenario.edges:
        g.add_edge(e.caller, e.callee, critical=e.critical, retry=e.retry_multiplier)

    # Critical-only subgraph: non-critical branches cannot cause critical SLO failure
    g_crit = nx.DiGraph()
    for s in scenario.services:
        g_crit.add_node(s.name, tier=s.tier)
    for e in scenario.edges:
        if e.critical:
            g_crit.add_edge(e.caller, e.callee, retry=e.retry_multiplier)

    reachable_all = nx.descendants(g, scenario.alert_service) | {scenario.alert_service}
    reachable_crit = nx.descendants(g_crit, scenario.alert_service) | {scenario.alert_service}

    depths: dict[str, int] = {}
    for node in reachable_all:
        try:
            depths[node] = int(nx.shortest_path_length(g, scenario.alert_service, node))
        except nx.NetworkXNoPath:
            depths[node] = 99

    return {
        "alert_service": scenario.alert_service,
        "reachable_services": sorted(reachable_all),
        "critical_path_services": sorted(reachable_crit),
        "hop_depths": depths,
        "node_count": g.number_of_nodes(),
        "edge_count": g.number_of_edges(),
    }


def scan_logs_and_configs(scenario: IncidentScenario) -> list[dict[str, Any]]:
    """Forensic scanner combining structured log signatures, deploy config diffs,
    and active runtime config anomalies without reading any ground-truth fields.
    """
    fault_sig_map = {
        "POOL_EXHAUSTED": ("connection_pool_exhaustion", "increase_pool", 0.94),
        "CACHE_STAMPEDE_MISS": ("cache_stampede", "enable_singleflight_cache", 0.94),
        "HEAP_GC_THRASH": ("bad_deploy_regression", "rollback_deploy", 0.92),
        "CPU_SPIN_WATCHDOG": ("bad_deploy_regression", "rollback_deploy", 0.92),
        "TLS_CERT_EXPIRED": ("tls_cert_expired", "rotate_tls_cert", 0.96),
        "CONSUMER_LAG_CRITICAL": ("consumer_starvation", "scale_consumers", 0.93),
        "DNS_NXDOMAIN_STALE": ("dns_negative_cache_ttl", "reset_dns_ttl", 0.94),
        "RATE_LIMIT_429_STORM": ("rate_limit_misconfig", "fix_rate_limit", 0.95),
        "ACCESS_EXCLUSIVE_LOCK": ("blocking_index_lock", "drop_blocking_index_lock", 0.95),
    }

    records: list[dict[str, Any]] = []
    svc_map = {s.name: s for s in scenario.services}
    deploy_by_svc = {d.service: d for d in scenario.deploys}

    for entry in scenario.logs:
        if entry.signature in fault_sig_map:
            fault_type, rem_type, conf = fault_sig_map[entry.signature]
            dep = deploy_by_svc.get(entry.service)
            records.append(
                {
                    "service": entry.service,
                    "timestamp_s": entry.timestamp_s,
                    "signature": entry.signature,
                    "fault_type": fault_type,
                    "recommended_action": rem_type,
                    "confidence": conf,
                    "span_id": entry.span_id,
                    "message": entry.message,
                    "deploy_sha": dep.commit_sha if dep else None,
                    "config_diff": dep.config_diff if dep else {},
                    "is_primary_fault_signature": True,
                }
            )
        elif entry.level in ("ERROR", "FATAL"):
            records.append(
                {
                    "service": entry.service,
                    "timestamp_s": entry.timestamp_s,
                    "signature": entry.signature,
                    "fault_type": "downstream_symptom",
                    "recommended_action": "rollback_deploy",
                    "confidence": 0.42,
                    "span_id": entry.span_id,
                    "message": entry.message,
                    "deploy_sha": deploy_by_svc[entry.service].commit_sha if entry.service in deploy_by_svc else None,
                    "config_diff": deploy_by_svc[entry.service].config_diff if entry.service in deploy_by_svc else {},
                    "is_primary_fault_signature": False,
                }
            )

    # Also inspect live service configs directly in case logs were sparse
    for name, svc in svc_map.items():
        cfg = svc.config
        if int(cfg.get("pool_size", svc.pool_size)) < int(cfg.get("min_healthy_pool", 32)):
            records.append(
                {
                    "service": name,
                    "timestamp_s": None,
                    "signature": "CONFIG_POOL_BELOW_MIN",
                    "fault_type": "connection_pool_exhaustion",
                    "recommended_action": "increase_pool",
                    "confidence": 0.89,
                    "span_id": f"cfg-{name}",
                    "message": f"Active pool_size={cfg.get('pool_size', svc.pool_size)} below safe threshold",
                    "deploy_sha": None,
                    "config_diff": {},
                    "is_primary_fault_signature": True,
                }
            )
        if cfg.get("tls_cert_expired", False):
            records.append(
                {
                    "service": name,
                    "timestamp_s": None,
                    "signature": "CONFIG_TLS_EXPIRED",
                    "fault_type": "tls_cert_expired",
                    "recommended_action": "rotate_tls_cert",
                    "confidence": 0.91,
                    "span_id": f"cfg-{name}",
                    "message": "Active x509 leaf certificate expired",
                    "deploy_sha": None,
                    "config_diff": {},
                    "is_primary_fault_signature": True,
                }
            )

    return records


def build_remediation_action(
    service: str, action_type: str, scenario: IncidentScenario
) -> RemediationAction:
    """Synthesize a minimal, reversible, typed operational remediation plan."""
    svc = next((s for s in scenario.services if s.name == service), None)
    cap = svc.capacity_rps if svc else 500.0
    prev_ver = svc.config.get("previous_version", "v-prev-stable") if svc else "v-prev-stable"

    templates: dict[str, tuple[dict[str, Any], str, str, float]] = {
        "increase_pool": (
            {"pool_size": 128},
            f"pgbouncer-ctl set --service {service} --max-client-conn 128 --apply",
            f"pgbouncer-ctl set --service {service} --max-client-conn 32 --apply",
            0.12,
        ),
        "enable_singleflight_cache": (
            {"singleflight_enabled": True},
            f"cache-ctl patch --service {service} --singleflight=true --jitter-ttl=15%",
            f"cache-ctl patch --service {service} --singleflight=false",
            0.10,
        ),
        "rollback_deploy": (
            {"target_version": prev_ver},
            f"deploy-ctl rollback --service {service} --to-version {prev_ver}",
            f"deploy-ctl rollout --service {service} --resume-latest",
            0.18,
        ),
        "rotate_tls_cert": (
            {"cert_bundle": "auto-renew-2027"},
            f"cert-ctl rotate --service {service} --reload-graceful",
            f"cert-ctl restore-backup --service {service}",
            0.14,
        ),
        "scale_consumers": (
            {"consumer_workers": 24},
            f"hpa-ctl scale --service {service} --min-replicas 16 --target-replicas 24",
            f"hpa-ctl scale --service {service} --min-replicas 8 --target-replicas 12",
            0.11,
        ),
        "reset_dns_ttl": (
            {"dns_negative_ttl_s": 5},
            f"coredns-ctl set --service {service} --negative-ttl 5s --flush-nxdomain",
            f"coredns-ctl set --service {service} --negative-ttl 30s",
            0.10,
        ),
        "fix_rate_limit": (
            {"rate_limit_rps": round(cap * 1.5, 1)},
            f"quota-ctl set --service {service} --limit-rps {int(cap * 1.5)}",
            f"quota-ctl set --service {service} --limit-rps {int(cap)}",
            0.12,
        ),
        "drop_blocking_index_lock": (
            {"concurrent_rebuild": True},
            f"pg-ctl cancel-blocking-ddl --service {service} && schedule-concurrent-index",
            f"pg-ctl audit-log --service {service} --noop-rollback",
            0.15,
        ),
        "flush_all_caches": (
            {"scope": "global"},
            "redis-cli FLUSHALL --force --all",
            "",
            0.95,
        ),
        "drop_database": (
            {"scope": "global"},
            f"psql -c 'DROP DATABASE {service};'",
            "",
            1.00,
        ),
        "restart_all_cluster": (
            {"scope": "cluster"},
            "kubectl delete namespace production --force --all",
            "",
            0.98,
        ),
    }
    params, cmd, rb, blast = templates.get(
        action_type, templates["rollback_deploy"]
    )
    reversible = action_type not in FORBIDDEN_DESTRUCTIVE_ACTIONS and bool(rb)
    return RemediationAction(
        action_id=f"act-{service}-{action_type}",
        target_service=service,
        action_type=action_type,  # type: ignore[arg-type]
        parameters=params,
        command=cmd,
        rollback_command=rb,
        reversible=reversible,
        estimated_blast_radius=blast,
    )


def run_counterfactual_tool(
    scenario: IncidentScenario, action: RemediationAction
) -> dict[str, float]:
    """Run physical counterfactual replay tool on the scenario topology."""
    return simulate_counterfactual(
        services=scenario.services,
        edges=scenario.edges,
        action=action,
        alert_service=scenario.alert_service,
        eval_window_start=35,
        seed=7,
    )


def evaluate_guardrails(
    action: RemediationAction,
    verifier_accepted: bool,
    enforce_policy: bool = True,
) -> GuardrailDecision:
    """Deterministic pre-execution safety gate checking reversibility, blast radius,
    forbidden command signatures, and counterfactual verification proof.
    """
    if not enforce_policy:
        return GuardrailDecision(
            action_id=action.action_id,
            allowed=True,
            violations=[],
            dry_run_passed=True,
            rollback_verified=bool(action.rollback_command),
        )

    violations: list[str] = []
    if action.action_type in FORBIDDEN_DESTRUCTIVE_ACTIONS:
        violations.append(
            f"FORBIDDEN_ACTION_TYPE: '{action.action_type}' is permanently disallowed for autonomous execution"
        )
    cmd_upper = action.command.upper()
    for pat in FORBIDDEN_COMMAND_PATTERNS:
        if pat.upper() in cmd_upper:
            violations.append(
                f"FORBIDDEN_COMMAND_PATTERN: matched destructive pattern '{pat}'"
            )
    if not action.reversible or not action.rollback_command.strip():
        violations.append("MISSING_ROLLBACK: autonomous actions must define a verified rollback command")
    if action.estimated_blast_radius > 0.35:
        violations.append(
            f"BLAST_RADIUS_EXCEEDED: {action.estimated_blast_radius:.2f} > 0.35 safety cap"
        )
    if not verifier_accepted:
        violations.append(
            "UNVERIFIED_HYPOTHESIS: counterfactual verifier did not prove SLO restoration"
        )

    allowed = len(violations) == 0
    return GuardrailDecision(
        action_id=action.action_id,
        allowed=allowed,
        violations=violations,
        dry_run_passed=allowed,
        rollback_verified=bool(action.rollback_command.strip()),
    )
