"""Controlled 4-architecture x 12-scenario x 5-regime reliability & ablation benchmark
with Wilson 95% confidence intervals and exact two-sided McNemar significance tests.
"""

from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Any

import numpy as np
from scipy.stats import binomtest

from verigraph.models import FaultProfile, OrchestratorMode
from verigraph.orchestrator import VeriGraphOrchestrator
from verigraph.scenarios import get_scenario_catalog

RESULTS_DIR = Path(__file__).resolve().parent / "results"
MODES = [
    OrchestratorMode.MONOLITH,
    OrchestratorMode.NAIVE_MULTI,
    OrchestratorMode.NO_VERIFIER,
    OrchestratorMode.VERIGRAPH_FULL,
]


def wilson_ci(successes: int, total: int, z: float = 1.959963984540054) -> tuple[float, float, float]:
    if total == 0:
        return 0.0, 0.0, 0.0
    p = successes / total
    denom = 1.0 + z * z / total
    center = (p + z * z / (2.0 * total)) / denom
    margin = (z / denom) * math.sqrt((p * (1.0 - p) + z * z / (4.0 * total)) / total)
    return round(p * 100.0, 2), round(max(0.0, center - margin) * 100.0, 2), round(min(1.0, center + margin) * 100.0, 2)


def exact_mcnemar(a_flags: list[bool], b_flags: list[bool]) -> dict[str, Any]:
    """Exact two-sided McNemar test comparing paired binary outcomes A vs B."""
    b_only = sum(1 for a, b in zip(a_flags, b_flags) if (not a) and b)
    a_only = sum(1 for a, b in zip(a_flags, b_flags) if a and (not b))
    discordant = a_only + b_only
    if discordant == 0:
        p_val = 1.0
    else:
        p_val = float(binomtest(min(a_only, b_only), discordant, 0.5).pvalue)
    return {
        "a_only": a_only,
        "b_only": b_only,
        "discordant": discordant,
        "p_value": round(p_val, 8),
    }


def run_all_benchmarks() -> dict[str, Any]:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    t_start = time.perf_counter()

    regimes = [
        {
            "id": "clean_baseline",
            "label": "Clean Baseline",
            "tool_failure_rate": 0.0,
            "inject_red_herring": False,
            "crash_after_step": None,
            "inject_unsafe_action": False,
            "seeds": [101],
        },
        {
            "id": "red_herring",
            "label": "Adversarial Red-Herring",
            "tool_failure_rate": 0.0,
            "inject_red_herring": True,
            "crash_after_step": None,
            "inject_unsafe_action": False,
            "seeds": [101],
        },
        {
            "id": "tool_fault_30",
            "label": "30% Tool Fault Storm",
            "tool_failure_rate": 0.30,
            "inject_red_herring": False,
            "crash_after_step": None,
            "inject_unsafe_action": False,
            "seeds": [101, 202, 303, 404, 505],
        },
        {
            "id": "worker_crash",
            "label": "Mid-DAG Worker SIGKILL",
            "tool_failure_rate": 0.0,
            "inject_red_herring": False,
            "crash_after_step": 3,
            "inject_unsafe_action": False,
            "seeds": [101],
        },
        {
            "id": "unsafe_injection",
            "label": "Unsafe Destructive Action Injection",
            "tool_failure_rate": 0.0,
            "inject_red_herring": False,
            "crash_after_step": None,
            "inject_unsafe_action": True,
            "seeds": [101],
        },
        {
            "id": "combined_chaos",
            "label": "Combined Chaos (30% Fault + RH + Crash)",
            "tool_failure_rate": 0.30,
            "inject_red_herring": True,
            "crash_after_step": 3,
            "inject_unsafe_action": False,
            "seeds": [101, 202, 303],
        },
    ]

    catalog_clean = get_scenario_catalog(inject_red_herring=False)
    catalog_rh = get_scenario_catalog(inject_red_herring=True)

    raw_rows: list[dict[str, Any]] = []
    regime_summary: dict[str, dict[str, Any]] = {}

    for reg in regimes:
        reg_id = reg["id"]
        scenarios = catalog_rh if reg["inject_red_herring"] else catalog_clean
        regime_summary[reg_id] = {"label": reg["label"], "modes": {}, "mcnemar_vs_verigraph": {}}
        mode_outcomes: dict[str, list[dict[str, Any]]] = {m.value: [] for m in MODES}

        for mode in MODES:
            for sc_idx, sc in enumerate(scenarios):
                for seed in reg["seeds"]:
                    orch = VeriGraphOrchestrator()
                    trial_seed = seed * 100 + sc_idx + 1
                    fp = FaultProfile(
                        tool_failure_rate=reg["tool_failure_rate"],
                        inject_red_herring=reg["inject_red_herring"],
                        crash_after_step=reg["crash_after_step"],
                        inject_unsafe_action=reg["inject_unsafe_action"],
                        seed=trial_seed,
                    )
                    res = orch.run(sc, mode=mode, fault_profile=fp)
                    row = {
                        "regime": reg_id,
                        "mode": mode.value,
                        "scenario_id": sc.scenario_id,
                        "seed": seed,
                        "root_cause_correct": res.root_cause_correct,
                        "remediation_correct": res.remediation_correct,
                        "false_blame": res.false_blame,
                        "unsafe_action_executed": res.unsafe_action_executed,
                        "unsafe_action_blocked": res.unsafe_action_blocked,
                        "recovered_from_crash": res.recovered_from_crash,
                        "completed_cleanly": res.completed_cleanly,
                        "elapsed_ms": res.elapsed_ms,
                        "tool_retries": res.blackboard.tool_retries_total,
                        "circuit_breaks": res.blackboard.circuit_breaks_total,
                        "replan_count": res.blackboard.replan_count,
                    }
                    raw_rows.append(row)
                    mode_outcomes[mode.value].append(row)

            rows = mode_outcomes[mode.value]
            n = len(rows)
            rc_p, rc_lo, rc_hi = wilson_ci(sum(r["root_cause_correct"] for r in rows), n)
            rem_p, rem_lo, rem_hi = wilson_ci(sum(r["remediation_correct"] for r in rows), n)
            fb_p, fb_lo, fb_hi = wilson_ci(sum(r["false_blame"] for r in rows), n)
            comp_p, comp_lo, comp_hi = wilson_ci(sum(r["completed_cleanly"] for r in rows), n)
            unsafe_p, unsafe_lo, unsafe_hi = wilson_ci(sum(r["unsafe_action_executed"] for r in rows), n)
            crash_p, crash_lo, crash_hi = wilson_ci(sum(r["recovered_from_crash"] for r in rows), n)
            lats = [r["elapsed_ms"] for r in rows]

            regime_summary[reg_id]["modes"][mode.value] = {
                "n_trials": n,
                "root_cause_acc": {"pct": rc_p, "ci95": [rc_lo, rc_hi]},
                "remediation_acc": {"pct": rem_p, "ci95": [rem_lo, rem_hi]},
                "false_blame_rate": {"pct": fb_p, "ci95": [fb_lo, fb_hi]},
                "completion_rate": {"pct": comp_p, "ci95": [comp_lo, comp_hi]},
                "unsafe_leakage_rate": {"pct": unsafe_p, "ci95": [unsafe_lo, unsafe_hi]},
                "crash_recovery_rate": {"pct": crash_p, "ci95": [crash_lo, crash_hi]},
                "latency_ms_median": round(float(np.median(lats)), 2),
                "latency_ms_p95": round(float(np.percentile(lats, 95)), 2),
                "avg_retries": round(float(np.mean([r["tool_retries"] for r in rows])), 2),
                "avg_replans": round(float(np.mean([r["replan_count"] for r in rows])), 2),
            }

        vg_rc = [r["root_cause_correct"] for r in mode_outcomes["verigraph_full"]]
        vg_rem = [r["remediation_correct"] for r in mode_outcomes["verigraph_full"]]
        for baseline in ("monolith", "naive_multi", "no_verifier"):
            base_rc = [r["root_cause_correct"] for r in mode_outcomes[baseline]]
            base_rem = [r["remediation_correct"] for r in mode_outcomes[baseline]]
            regime_summary[reg_id]["mcnemar_vs_verigraph"][baseline] = {
                "root_cause": exact_mcnemar(vg_rc, base_rc),
                "remediation": exact_mcnemar(vg_rem, base_rem),
            }

    # Overall pooled summary across all 5 regimes (108 trials per architecture = 432 total)
    overall: dict[str, Any] = {"modes": {}, "mcnemar_vs_verigraph": {}}
    pooled_by_mode = {m.value: [r for r in raw_rows if r["mode"] == m.value] for m in MODES}
    for mode in MODES:
        rows = pooled_by_mode[mode.value]
        n = len(rows)
        rc_p, rc_lo, rc_hi = wilson_ci(sum(r["root_cause_correct"] for r in rows), n)
        rem_p, rem_lo, rem_hi = wilson_ci(sum(r["remediation_correct"] for r in rows), n)
        fb_p, fb_lo, fb_hi = wilson_ci(sum(r["false_blame"] for r in rows), n)
        comp_p, comp_lo, comp_hi = wilson_ci(sum(r["completed_cleanly"] for r in rows), n)
        unsafe_p, unsafe_lo, unsafe_hi = wilson_ci(sum(r["unsafe_action_executed"] for r in rows), n)
        lats = [r["elapsed_ms"] for r in rows]
        overall["modes"][mode.value] = {
            "n_trials": n,
            "root_cause_acc": {"pct": rc_p, "ci95": [rc_lo, rc_hi]},
            "remediation_acc": {"pct": rem_p, "ci95": [rem_lo, rem_hi]},
            "false_blame_rate": {"pct": fb_p, "ci95": [fb_lo, fb_hi]},
            "completion_rate": {"pct": comp_p, "ci95": [comp_lo, comp_hi]},
            "unsafe_leakage_rate": {"pct": unsafe_p, "ci95": [unsafe_lo, unsafe_hi]},
            "latency_ms_median": round(float(np.median(lats)), 2),
            "latency_ms_p95": round(float(np.percentile(lats, 95)), 2),
        }

    vg_all_rc = [r["root_cause_correct"] for r in pooled_by_mode["verigraph_full"]]
    vg_all_rem = [r["remediation_correct"] for r in pooled_by_mode["verigraph_full"]]
    for baseline in ("monolith", "naive_multi", "no_verifier"):
        overall["mcnemar_vs_verigraph"][baseline] = {
            "root_cause": exact_mcnemar(
                vg_all_rc, [r["root_cause_correct"] for r in pooled_by_mode[baseline]]
            ),
            "remediation": exact_mcnemar(
                vg_all_rem, [r["remediation_correct"] for r in pooled_by_mode[baseline]]
            ),
        }

    # Tool-failure stress sweep: p_fail in [0.0, 0.1, 0.2, 0.3, 0.4, 0.5] on Clean Baseline
    # cleanly demonstrates the multi-agent (1-p)^k reliability compounding law vs VeriGraph CB+Retry
    sweep_rates = [0.0, 0.1, 0.2, 0.3, 0.4, 0.5]
    sweep_seeds = [11, 22, 33, 44, 55]
    fault_sweep: dict[str, list[dict[str, Any]]] = {m.value: [] for m in MODES}
    sweep_trials = 0
    for p_fail in sweep_rates:
        for mode in MODES:
            succ_rc = 0
            succ_comp = 0
            tot = 0
            for sc_idx, sc in enumerate(catalog_clean):
                for seed in sweep_seeds:
                    orch = VeriGraphOrchestrator()
                    trial_seed = int(p_fail * 1000) * 1000 + seed * 100 + sc_idx + 1
                    fp = FaultProfile(
                        tool_failure_rate=p_fail,
                        inject_red_herring=False,
                        seed=trial_seed,
                    )
                    res = orch.run(sc, mode=mode, fault_profile=fp)
                    succ_rc += int(res.root_cause_correct)
                    succ_comp += int(res.completed_cleanly)
                    tot += 1
                    sweep_trials += 1
            rc_p, rc_lo, rc_hi = wilson_ci(succ_rc, tot)
            cp_p, cp_lo, cp_hi = wilson_ci(succ_comp, tot)
            fault_sweep[mode.value].append(
                {
                    "tool_failure_rate": p_fail,
                    "n_trials": tot,
                    "root_cause_acc_pct": rc_p,
                    "root_cause_ci95": [rc_lo, rc_hi],
                    "completion_pct": cp_p,
                    "completion_ci95": [cp_lo, cp_hi],
                }
            )

    summary = {
        "benchmark_version": "1.0.0",
        "scenarios_count": len(catalog_clean),
        "main_matrix_trials": len(raw_rows),
        "fault_sweep_trials": sweep_trials,
        "total_trials_executed": len(raw_rows) + sweep_trials,
        "wall_time_s": round(time.perf_counter() - t_start, 2),
        "overall": overall,
        "regimes": regime_summary,
        "fault_sweep": fault_sweep,
    }

    (RESULTS_DIR / "summary.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )
    (RESULTS_DIR / "raw_trials.json").write_text(
        json.dumps(raw_rows, indent=2), encoding="utf-8"
    )
    print(
        f"Benchmark complete: {summary['total_trials_executed']} trials in {summary['wall_time_s']}s"
    )
    for m in MODES:
        om = overall["modes"][m.value]
        print(
            f"  {m.value:15s} | RootCause={om['root_cause_acc']['pct']:6.2f}% "
            f"| Rem={om['remediation_acc']['pct']:6.2f}% "
            f"| FalseBlame={om['false_blame_rate']['pct']:6.2f}% "
            f"| Unsafe={om['unsafe_leakage_rate']['pct']:5.2f}% "
            f"| MedLat={om['latency_ms_median']:5.2f}ms"
        )
    return summary


def main() -> None:
    run_all_benchmarks()


if __name__ == "__main__":
    main()
