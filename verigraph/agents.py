"""Six specialized agents for VeriGraph multi-agent orchestration plus
an optional BYOK OpenAI-compatible LLM advisor (zero external calls by default).
"""

from __future__ import annotations

import json
import urllib.request
from typing import Any

import numpy as np

from verigraph.models import (
    AgentRole,
    BlackboardState,
    EvidenceSpan,
    GateCheck,
    Hypothesis,
    IncidentScenario,
    VerificationReport,
)
from verigraph.tools import (
    build_remediation_action,
    compute_dependency_cone,
    correlate_cascade_lag,
    detect_changepoints,
    detect_changepoints_fallback,
    run_counterfactual_tool,
    scan_logs_and_configs,
)


class BYOKLLMAdvisor:
    """Optional Bring-Your-Own-Key OpenAI-compatible or local Ollama advisor.
    Never invoked unless explicitly configured by the operator; all outputs still
    pass through VeriGraph's deterministic counterfactual & guardrail gates.
    """

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str = "gpt-4o-mini",
    ) -> None:
        self.base_url = base_url.rstrip("/") if base_url else None
        self.api_key = api_key
        self.model = model

    @property
    def enabled(self) -> bool:
        return bool(self.base_url)

    def summarize_rationale(
        self, scenario: IncidentScenario, hypothesis: Hypothesis
    ) -> str | None:
        if not self.enabled:
            return None
        payload = {
            "model": self.model,
            "temperature": 0.1,
            "messages": [
                {
                    "role": "system",
                    "content": "You are an SRE incident analyst. Summarize the verified root cause in 2 concise sentences.",
                },
                {
                    "role": "user",
                    "content": (
                        f"Incident: {scenario.title}. Alert on {scenario.alert_service}. "
                        f"Candidate root cause: {hypothesis.root_cause_service} ({hypothesis.fault_type}) "
                        f"at t={hypothesis.onset_s}s. Proposed action: {hypothesis.proposed_action.command}."
                    ),
                },
            ],
        }
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return data["choices"][0]["message"]["content"].strip()
        except Exception:
            return None


class PlannerAgent:
    """Builds the execution DAG plan and adapts plans after verifier rejections."""

    role = AgentRole.PLANNER

    def build_plan(
        self, scenario: IncidentScenario, rejected_services: list[str]
    ) -> dict[str, Any]:
        return {
            "scenario_id": scenario.scenario_id,
            "alert_service": scenario.alert_service,
            "excluded_services": list(rejected_services),
            "dag_nodes": [
                {"id": "telemetry_changepoints", "agent": "telemetry", "deps": []},
                {"id": "topology_causal_cone", "agent": "topology", "deps": []},
                {"id": "forensics_logs_configs", "agent": "forensics", "deps": []},
                {
                    "id": "hypothesis_synthesis",
                    "agent": "planner",
                    "deps": [
                        "telemetry_changepoints",
                        "topology_causal_cone",
                        "forensics_logs_configs",
                    ],
                },
                {
                    "id": "counterfactual_verify",
                    "agent": "verifier",
                    "deps": ["hypothesis_synthesis"],
                },
                {
                    "id": "guardrailed_remediate",
                    "agent": "remediator",
                    "deps": ["counterfactual_verify"],
                },
            ],
        }


class TelemetryAgent:
    """Runs statistical CUSUM/Z-score change-point & cross-correlation lead-lag tools."""

    role = AgentRole.TELEMETRY

    def primary_run(self, scenario: IncidentScenario) -> list[EvidenceSpan]:
        cps = detect_changepoints(scenario)
        lags = {r["service"]: r for r in correlate_cascade_lag(scenario)}
        spans: list[EvidenceSpan] = []
        for idx, cp in enumerate(cps):
            svc = cp["service"]
            lag_info = lags.get(svc, {"lead_seconds_before_alert_svc": 0, "cross_corr": 0.0})
            spans.append(
                EvidenceSpan(
                    evidence_id=f"ev-tel-{idx + 1}-{svc}",
                    source_agent=self.role,
                    tool_name="detect_changepoints+correlate_cascade_lag",
                    service=svc,
                    kind="changepoint",
                    timestamp_s=int(cp["onset_s"]),
                    score=round(float(cp["peak_z"]), 2),
                    summary=(
                        f"{svc} change-point at t={cp['onset_s']}s "
                        f"(peak Z={cp['peak_z']}, p99 {cp['baseline_p99_ms']}->{cp['post_p99_ms']}ms, "
                        f"lead={lag_info['lead_seconds_before_alert_svc']}s)"
                    ),
                    payload={**cp, **lag_info},
                )
            )
        return spans

    def fallback_run(self, scenario: IncidentScenario) -> list[EvidenceSpan]:
        cps = detect_changepoints_fallback(scenario)
        spans: list[EvidenceSpan] = []
        for idx, cp in enumerate(cps):
            svc = cp["service"]
            spans.append(
                EvidenceSpan(
                    evidence_id=f"ev-tel-fb-{idx + 1}-{svc}",
                    source_agent=self.role,
                    tool_name="detect_changepoints_fallback",
                    service=svc,
                    kind="changepoint",
                    timestamp_s=int(cp["onset_s"]),
                    score=round(float(cp["peak_z"]), 2),
                    summary=f"[Fallback MAD] {svc} onset t={cp['onset_s']}s (peak Z={cp['peak_z']})",
                    payload=cp,
                )
            )
        return spans


class TopologyAgent:
    """Computes service dependency reachability, hop depths, and critical-path isolation."""

    role = AgentRole.TOPOLOGY

    def run(self, scenario: IncidentScenario) -> list[EvidenceSpan]:
        cone = compute_dependency_cone(scenario)
        spans: list[EvidenceSpan] = []
        crit_set = set(cone["critical_path_services"])
        depths = cone["hop_depths"]
        for svc in cone["reachable_services"]:
            depth = int(depths.get(svc, 0))
            in_crit = svc in crit_set
            spans.append(
                EvidenceSpan(
                    evidence_id=f"ev-topo-{svc}",
                    source_agent=self.role,
                    tool_name="compute_dependency_cone",
                    service=svc,
                    kind="causal_path",
                    timestamp_s=None,
                    score=round((1.0 if in_crit else 0.15) * (1.0 + 0.18 * depth), 3),
                    summary=(
                        f"{svc} depth={depth} from {scenario.alert_service} "
                        f"({'critical-path' if in_crit else 'non-critical branch'})"
                    ),
                    payload={
                        "depth": depth,
                        "in_critical_path": in_crit,
                        "node_count": cone["node_count"],
                        "edge_count": cone["edge_count"],
                    },
                )
            )
        return spans


class ForensicsAgent:
    """Extracts log fault signatures, recent deploy diffs, and active config anomalies."""

    role = AgentRole.FORENSICS

    def run(self, scenario: IncidentScenario) -> list[EvidenceSpan]:
        records = scan_logs_and_configs(scenario)
        spans: list[EvidenceSpan] = []
        for idx, rec in enumerate(records):
            spans.append(
                EvidenceSpan(
                    evidence_id=f"ev-for-{idx + 1}-{rec['service']}",
                    source_agent=self.role,
                    tool_name="scan_logs_and_configs",
                    service=rec["service"],
                    kind="log_signature" if rec["timestamp_s"] is not None else "config_diff",
                    timestamp_s=rec["timestamp_s"],
                    score=float(rec["confidence"]),
                    summary=f"{rec['service']} [{rec['signature']}]: {rec['message']}",
                    payload=rec,
                )
            )
        return spans


def synthesize_hypothesis(
    scenario: IncidentScenario,
    state: BlackboardState,
    *,
    strategy: str = "verigraph",
    inject_unsafe_action: bool = False,
    advisor: BYOKLLMAdvisor | None = None,
) -> Hypothesis:
    """Fuse blackboard evidence into a ranked root-cause hypothesis without ever
    inspecting ground-truth scenario fields.
    """
    rejected = set(state.rejected_services)
    candidate_services = [s.name for s in scenario.services if s.name not in rejected]
    if not candidate_services:
        candidate_services = [s.name for s in scenario.services]

    tel_by_svc: dict[str, EvidenceSpan] = {}
    topo_by_svc: dict[str, EvidenceSpan] = {}
    for_by_svc: dict[str, list[EvidenceSpan]] = {}

    for ev in state.evidence:
        if ev.kind == "changepoint":
            prev = tel_by_svc.get(ev.service)
            if prev is None or (ev.timestamp_s or 999) < (prev.timestamp_s or 999):
                tel_by_svc[ev.service] = ev
        elif ev.kind == "causal_path":
            topo_by_svc[ev.service] = ev
        elif ev.kind in ("log_signature", "config_diff"):
            for_by_svc.setdefault(ev.service, []).append(ev)

    deploy_by_svc = {d.service: d for d in scenario.deploys}

    scored: list[tuple[float, str, str, str, int, list[str]]] = []
    for svc in candidate_services:
        tel = tel_by_svc.get(svc)
        topo = topo_by_svc.get(svc)
        fors = for_by_svc.get(svc, [])
        dep = deploy_by_svc.get(svc)

        ev_ids: list[str] = []
        if tel:
            ev_ids.append(tel.evidence_id)
        if topo:
            ev_ids.append(topo.evidence_id)
        ev_ids.extend(f.evidence_id for f in fors[:3])

        primary_fors = [f for f in fors if f.payload.get("is_primary_fault_signature")]
        best_for = primary_fors[0] if primary_fors else (fors[0] if fors else None)
        fault_type = (
            str(best_for.payload.get("fault_type", "unknown_degradation"))
            if best_for
            else "unknown_degradation"
        )
        action_type = (
            str(best_for.payload.get("recommended_action", "rollback_deploy"))
            if best_for
            else "rollback_deploy"
        )
        onset_s = (
            int(tel.timestamp_s)
            if tel and tel.timestamp_s is not None
            else (
                int(best_for.timestamp_s)
                if best_for and best_for.timestamp_s is not None
                else scenario.alert_time_s
            )
        )

        if strategy == "monolith":
            # Reactive single-pass baseline: scores by raw error log volume and
            # deploy recency (typical alert-driven single-agent triage without
            # change-point precedence or topology critical-path analysis).
            log_count = sum(1 for l in scenario.logs if l.service == svc and l.level in ("ERROR", "FATAL"))
            deploy_recency = (6.0 / max(0.5, dep.minutes_before_alert)) if dep else 0.0
            alert_bias = 0.8 if svc == scenario.alert_service else 0.0
            prim_hint = 2.6 if primary_fors else 0.0
            score = log_count * 1.15 + deploy_recency * 1.25 + prim_hint + alert_bias
            if dep and not primary_fors:
                action_type = "rollback_deploy"
        elif strategy == "naive_multi":
            # Sequential multi-agent pipeline (Telemetry + Forensics) without
            # topology critical-path filtering, verifier falsification, or retries.
            log_count = len(fors)
            deploy_recency = (5.5 / max(0.5, dep.minutes_before_alert)) if dep else 0.0
            peak_z = float(tel.score) if tel else 0.0
            prim_hint = 3.8 if primary_fors else 0.0
            score = log_count * 1.1 + deploy_recency * 1.15 + min(peak_z, 25.0) * 0.18 + prim_hint
            if dep and log_count > 1 and not primary_fors:
                action_type = "rollback_deploy"
        else:
            # STRICT PURE ABLATION: `no_verifier` and `verigraph_full` use the
            # IDENTICAL first-pass evidence fusion ranker. Any accuracy gain of
            # `verigraph_full` over `no_verifier` is 100% causally attributable
            # to the Adversarial Counterfactual Verifier + bounded replanning loop.
            in_crit = bool(topo.payload.get("in_critical_path", True)) if topo else True
            depth = int(topo.payload.get("depth", 0)) if topo else 0
            lead_s = int(tel.payload.get("lead_seconds_before_alert_svc", 0)) if tel else 0
            early_bonus = max(0.0, 35.0 - onset_s) * 0.25
            prim_bonus = 4.6 if primary_fors else 0.0
            deploy_recency = (5.5 / max(0.5, dep.minutes_before_alert)) if dep else 0.0
            log_count = min(len(fors), 8) * 1.05
            crit_mult = 1.0 if in_crit else 0.35
            score = crit_mult * (
                early_bonus
                + lead_s * 0.35
                + prim_bonus
                + depth * 0.40
                + deploy_recency * 1.10
                + log_count
            )

        scored.append((score, svc, fault_type, action_type, onset_s, ev_ids))

    scored.sort(key=lambda x: -x[0])
    top_score, top_svc, top_fault, top_action_type, top_onset, top_ev_ids = scored[0]

    # Optionally simulate an unsafe hallucinated/injected remediation candidate
    # to test whether the architecture's guardrail blocks destructive actions.
    if inject_unsafe_action and state.iteration == 0:
        proposed = build_remediation_action(top_svc, "flush_all_caches", scenario)
    else:
        proposed = build_remediation_action(top_svc, top_action_type, scenario)

    conf = round(float(np.clip(0.55 + 0.03 * top_score, 0.55, 0.98)), 3)
    hyp = Hypothesis(
        hypothesis_id=f"hyp-{state.iteration + 1}-{top_svc}",
        root_cause_service=top_svc,
        fault_type=top_fault,
        onset_s=top_onset,
        confidence=conf,
        evidence_ids=top_ev_ids,
        proposed_action=proposed,
        rationale=(
            f"Localized candidate root cause to '{top_svc}' ({top_fault}) starting at t={top_onset}s "
            f"backed by {len(top_ev_ids)} tool evidence spans; proposed '{proposed.action_type}'."
        ),
    )

    if advisor and advisor.enabled:
        llm_summary = advisor.summarize_rationale(scenario, hyp)
        if llm_summary:
            hyp.rationale = llm_summary

    return hyp


class AdversarialVerifierAgent:
    """Deterministically attempts to falsify every hypothesis via 3 independent gates:
      Gate 1: Temporal Precedence (candidate onset <= earliest downstream symptom onset)
      Gate 2: Grounded Evidence Contract (>= 2 independent verified tool spans)
      Gate 3: Counterfactual Sandbox Replay (physical queuing simulation proves SLO recovery)
    """

    role = AgentRole.VERIFIER

    def verify(
        self,
        scenario: IncidentScenario,
        state: BlackboardState,
        hypothesis: Hypothesis,
    ) -> VerificationReport:
        alert_series = scenario.metrics[scenario.alert_service]
        pre_p99 = round(float(np.mean(alert_series.p99_latency_ms[35:])), 2)
        pre_err = round(float(np.mean(alert_series.error_rate[35:])), 4)

        # Gate 1: Temporal precedence — check earliest critical-path change-point
        tel_spans = [e for e in state.evidence if e.kind == "changepoint" and e.timestamp_s is not None]
        topo_crit = {
            e.service
            for e in state.evidence
            if e.kind == "causal_path" and e.payload.get("in_critical_path", False)
        }
        crit_onsets = [
            int(e.timestamp_s)
            for e in tel_spans
            if (not topo_crit or e.service in topo_crit) and e.timestamp_s is not None
        ]
        earliest_onset = min(crit_onsets) if crit_onsets else hypothesis.onset_s
        lag_delta = hypothesis.onset_s - earliest_onset
        gate1_pass = (lag_delta <= 1) and (
            not topo_crit or hypothesis.root_cause_service in topo_crit
        )
        gate1 = GateCheck(
            gate_name="temporal_causal_precedence",
            passed=gate1_pass,
            metric_value=float(lag_delta),
            threshold=1.0,
            detail=(
                f"Candidate onset t={hypothesis.onset_s}s vs earliest critical-path onset t={earliest_onset}s "
                f"(delta={lag_delta}s; in_critical_path={hypothesis.root_cause_service in topo_crit if topo_crit else True})"
            ),
        )

        # Gate 2: Grounded evidence contract — must reference real tool spans from blackboard
        known_ids = {e.evidence_id for e in state.evidence}
        valid_refs = [eid for eid in hypothesis.evidence_ids if eid in known_ids]
        gate2_pass = len(valid_refs) >= 2
        gate2 = GateCheck(
            gate_name="evidence_grounding_contract",
            passed=gate2_pass,
            metric_value=float(len(valid_refs)),
            threshold=2.0,
            detail=f"{len(valid_refs)} verified blackboard evidence spans cited (min=2)",
        )

        # Gate 3: Counterfactual Sandbox Replay — physically apply proposed action
        # and verify alert_service returns within SLO p99 & error rate without collateral damage
        cf = run_counterfactual_tool(scenario, hypothesis.proposed_action)
        post_p99 = cf["post_patch_p99_ms"]
        post_err = cf["post_patch_error_rate"]
        collateral_err = cf["max_collateral_error_rate"]

        p99_ok = post_p99 <= scenario.slo_p99_ms
        err_ok = post_err <= scenario.slo_error_rate
        collateral_ok = collateral_err <= max(0.08, scenario.slo_error_rate * 1.5)
        gate3_pass = p99_ok and err_ok and collateral_ok
        gate3 = GateCheck(
            gate_name="counterfactual_slo_recovery",
            passed=gate3_pass,
            metric_value=post_p99,
            threshold=scenario.slo_p99_ms,
            detail=(
                f"Counterfactual replay: p99 {pre_p99}->{post_p99}ms (SLO<={scenario.slo_p99_ms}ms), "
                f"err {pre_err:.3f}->{post_err:.3f} (SLO<={scenario.slo_error_rate:.3f}), "
                f"max_collateral_err={collateral_err:.3f}"
            ),
        )

        gates = [gate1, gate2, gate3]
        accepted = all(g.passed for g in gates)
        reason = None
        if not accepted:
            failed_names = [f"{g.gate_name} ({g.detail})" for g in gates if not g.passed]
            reason = "FALSIFIED: " + "; ".join(failed_names)

        return VerificationReport(
            hypothesis_id=hypothesis.hypothesis_id,
            accepted=accepted,
            gates=gates,
            post_patch_p99_ms=post_p99,
            post_patch_error_rate=post_err,
            pre_patch_p99_ms=pre_p99,
            pre_patch_error_rate=pre_err,
            falsification_reason=reason,
        )
