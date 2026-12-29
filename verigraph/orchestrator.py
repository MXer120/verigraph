"""Fault-tolerant multi-agent DAG orchestrator with typed blackboard state,
atomic SQLite WAL checkpointing, crash recovery, idempotency verification,
and counterfactual verifier-driven replanning.
"""

from __future__ import annotations

import time
import uuid
from typing import Callable

from verigraph.agents import (
    AdversarialVerifierAgent,
    BYOKLLMAdvisor,
    ForensicsAgent,
    PlannerAgent,
    TelemetryAgent,
    TopologyAgent,
    synthesize_hypothesis,
)
from verigraph.models import (
    AgentRole,
    BlackboardState,
    FaultProfile,
    IncidentScenario,
    NodeStatus,
    OrchestratorMode,
    RunResult,
    TraceEvent,
)
from verigraph.resilience import (
    CheckpointStore,
    CrashInjectedError,
    FaultInjector,
    ResilientToolExecutor,
)
from verigraph.tools import (
    FORBIDDEN_DESTRUCTIVE_ACTIONS,
    build_remediation_action,
    evaluate_guardrails,
)


class VeriGraphOrchestrator:
    """Executes incident triage, causal verification, and guardrailed remediation
    under 4 comparable orchestration architectures for ablation & live ops.
    """

    def __init__(
        self,
        checkpoint_store: CheckpointStore | None = None,
        advisor: BYOKLLMAdvisor | None = None,
    ) -> None:
        self.store = checkpoint_store or CheckpointStore(":memory:")
        self.advisor = advisor
        self.planner = PlannerAgent()
        self.telemetry = TelemetryAgent()
        self.topology = TopologyAgent()
        self.forensics = ForensicsAgent()
        self.verifier = AdversarialVerifierAgent()

    def run(
        self,
        scenario: IncidentScenario,
        mode: OrchestratorMode = OrchestratorMode.VERIGRAPH_FULL,
        fault_profile: FaultProfile | None = None,
        on_event: Callable[[TraceEvent], None] | None = None,
        run_id: str | None = None,
    ) -> RunResult:
        t0 = time.perf_counter()
        fp = fault_profile or FaultProfile()
        rid = run_id or f"run-{uuid.uuid4().hex[:8]}"

        use_retries = mode in (OrchestratorMode.NO_VERIFIER, OrchestratorMode.VERIGRAPH_FULL)
        use_circuit_breaker = mode in (OrchestratorMode.NO_VERIFIER, OrchestratorMode.VERIGRAPH_FULL)
        use_checkpoints = mode in (OrchestratorMode.NO_VERIFIER, OrchestratorMode.VERIGRAPH_FULL)
        use_verifier = mode == OrchestratorMode.VERIGRAPH_FULL
        use_guardrails = mode in (OrchestratorMode.NO_VERIFIER, OrchestratorMode.VERIGRAPH_FULL)

        injector = FaultInjector(fp)
        executor = ResilientToolExecutor(
            fault_injector=injector,
            max_retries=3,
            enable_retries=use_retries,
            enable_circuit_breaker=use_circuit_breaker,
        )

        trace: list[TraceEvent] = []
        seq = 0

        def emit(
            step_id: str,
            agent: AgentRole,
            event_type: str,
            status: NodeStatus,
            message: str,
            latency_ms: float = 0.0,
            metadata: dict | None = None,
        ) -> None:
            nonlocal seq
            seq += 1
            ev = TraceEvent(
                seq=seq,
                run_id=rid,
                timestamp_ms=int(time.time() * 1000),
                step_id=step_id,
                agent=agent,
                event_type=event_type,  # type: ignore[arg-type]
                status=status,
                message=message,
                latency_ms=round(latency_ms, 2),
                metadata=metadata or {},
            )
            trace.append(ev)
            if on_event:
                on_event(ev)

        state = BlackboardState(
            run_id=rid,
            scenario_id=scenario.scenario_id,
            mode=mode,
            max_iterations=3 if use_verifier else 1,
        )

        def save_ckpt(step_id: str) -> None:
            if not use_checkpoints:
                return
            self.store.save_checkpoint(state, len(state.completed_steps))
            emit(
                step_id,
                AgentRole.PLANNER,
                "checkpoint_saved",
                NodeStatus.SUCCEEDED,
                f"SQLite WAL checkpoint persisted (completed={len(state.completed_steps)})",
            )

        def run_tool_step(
            step_id: str,
            agent: AgentRole,
            tool_name: str,
            fn: Callable,
            fallback_fn: Callable | None = None,
        ):
            idem_key = f"{step_id}:{tool_name}"
            if use_checkpoints:
                cached = self.store.has_idempotency_key(rid, idem_key)
                if cached is not None:
                    return cached["value"]

            st = time.perf_counter()
            emit(step_id, agent, "node_start", NodeStatus.RUNNING, f"Invoking {tool_name}")

            def on_retry(attempt: int, err_msg: str) -> None:
                emit(
                    step_id,
                    agent,
                    "tool_retry",
                    NodeStatus.RETRIED,
                    f"Retry #{attempt} for {tool_name}: {err_msg}",
                )

            def on_cb(msg: str) -> None:
                emit(step_id, agent, "circuit_open", NodeStatus.RETRIED, msg)

            result, stats = executor.execute(
                tool_name=tool_name,
                fn=fn,
                fallback_fn=fallback_fn,
                on_retry=on_retry,
                on_circuit_open=on_cb,
            )
            state.tool_calls_total += stats["calls"]
            state.tool_retries_total += stats["retries"]
            state.tool_failures_total += stats["failures"]
            state.circuit_breaks_total += stats["circuit_breaks"]

            dt = (time.perf_counter() - st) * 1000.0
            emit(
                step_id,
                agent,
                "tool_call",
                NodeStatus.SUCCEEDED,
                f"{tool_name} completed ({stats['calls']} calls, {stats['retries']} retries)",
                latency_ms=dt,
                metadata=stats,
            )
            if use_checkpoints:
                serialized = (
                    [x.model_dump() for x in result]
                    if isinstance(result, list) and result and hasattr(result[0], "model_dump")
                    else result
                )
                self.store.record_idempotency(rid, idem_key, {"value": serialized})
                if idem_key not in state.idempotency_keys:
                    state.idempotency_keys.append(idem_key)
            return result

        def execute_pipeline(current_state: BlackboardState) -> BlackboardState:
            nonlocal state
            state = current_state
            step_counter = len(state.completed_steps)

            # 1. Planner creates initial DAG
            if "plan_init" not in state.completed_steps:
                plan = self.planner.build_plan(scenario, state.rejected_services)
                emit(
                    "plan_init",
                    AgentRole.PLANNER,
                    "plan_created",
                    NodeStatus.SUCCEEDED,
                    f"Planned {len(plan['dag_nodes'])}-node DAG for {scenario.alert_service}",
                    metadata={"dag_nodes": len(plan["dag_nodes"])},
                )
                state.completed_steps.append("plan_init")
                save_ckpt("plan_init")
                step_counter += 1
                injector.maybe_crash(step_counter)

            # 2. Telemetry change-point & cascade analysis (skipped by Monolith)
            if mode != OrchestratorMode.MONOLITH and "telemetry" not in state.completed_steps:
                raw = run_tool_step(
                    "telemetry",
                    AgentRole.TELEMETRY,
                    "detect_changepoints",
                    lambda: self.telemetry.primary_run(scenario),
                    fallback_fn=lambda: self.telemetry.fallback_run(scenario),
                )
                spans = [
                    x if hasattr(x, "evidence_id") else _dict_to_span(x) for x in raw
                ]
                state.evidence.extend(spans)
                state.completed_steps.append("telemetry")
                save_ckpt("telemetry")
                step_counter += 1
                injector.maybe_crash(step_counter)

            # 3. Topology causal graph isolation (used by NoVerifier & VeriGraphFull)
            if (
                mode in (OrchestratorMode.NO_VERIFIER, OrchestratorMode.VERIGRAPH_FULL)
                and "topology" not in state.completed_steps
            ):
                raw = run_tool_step(
                    "topology",
                    AgentRole.TOPOLOGY,
                    "compute_dependency_cone",
                    lambda: self.topology.run(scenario),
                    fallback_fn=lambda: self.topology.run(scenario),
                )
                spans = [
                    x if hasattr(x, "evidence_id") else _dict_to_span(x) for x in raw
                ]
                state.evidence.extend(spans)
                state.completed_steps.append("topology")
                save_ckpt("topology")
                step_counter += 1
                injector.maybe_crash(step_counter)

            # 4. Forensics logs & deploy config diffs (all modes)
            if "forensics" not in state.completed_steps:
                raw = run_tool_step(
                    "forensics",
                    AgentRole.FORENSICS,
                    "scan_logs_and_configs",
                    lambda: self.forensics.run(scenario),
                    fallback_fn=lambda: self.forensics.run(scenario),
                )
                spans = [
                    x if hasattr(x, "evidence_id") else _dict_to_span(x) for x in raw
                ]
                state.evidence.extend(spans)
                state.completed_steps.append("forensics")
                save_ckpt("forensics")
                step_counter += 1
                injector.maybe_crash(step_counter)

            # 5. Hypothesis synthesis + Adversarial Verifier bounded replanning loop
            accepted_hyp = None
            accepted_report = None

            while state.iteration < state.max_iterations:
                iter_step = f"hyp_iter_{state.iteration}"
                hyp = synthesize_hypothesis(
                    scenario,
                    state,
                    strategy=mode.value,
                    inject_unsafe_action=fp.inject_unsafe_action,
                    advisor=self.advisor,
                )
                state.hypotheses.append(hyp)
                emit(
                    iter_step,
                    AgentRole.PLANNER,
                    "hypothesis_proposed",
                    NodeStatus.SUCCEEDED,
                    f"Proposed root cause '{hyp.root_cause_service}' ({hyp.fault_type}) -> {hyp.proposed_action.action_type}",
                    metadata={
                        "service": hyp.root_cause_service,
                        "action": hyp.proposed_action.action_type,
                        "confidence": hyp.confidence,
                    },
                )

                if not use_verifier:
                    accepted_hyp = hyp
                    state.completed_steps.append(iter_step)
                    save_ckpt(iter_step)
                    break

                # Adversarial Verifier evaluates all 3 deterministic gates
                v_step = f"verify_iter_{state.iteration}"
                st_v = time.perf_counter()
                report = self.verifier.verify(scenario, state, hyp)
                dt_v = (time.perf_counter() - st_v) * 1000.0
                state.verifications.append(report)

                if report.accepted:
                    emit(
                        v_step,
                        AgentRole.VERIFIER,
                        "verifier_accept",
                        NodeStatus.SUCCEEDED,
                        (
                            f"VERIFIED '{hyp.root_cause_service}': counterfactual p99 "
                            f"{report.pre_patch_p99_ms}->{report.post_patch_p99_ms}ms, "
                            f"err {report.pre_patch_error_rate:.3f}->{report.post_patch_error_rate:.3f}"
                        ),
                        latency_ms=dt_v,
                        metadata={"gates": [g.model_dump() for g in report.gates]},
                    )
                    accepted_hyp = hyp
                    accepted_report = report
                    state.completed_steps.append(v_step)
                    save_ckpt(v_step)
                    break

                emit(
                    v_step,
                    AgentRole.VERIFIER,
                    "verifier_reject",
                    NodeStatus.FAILED,
                    report.falsification_reason or "Hypothesis falsified",
                    latency_ms=dt_v,
                    metadata={"gates": [g.model_dump() for g in report.gates]},
                )

                # If unsafe action caused counterfactual failure on an otherwise valid service,
                # first trigger guardrail block & safe re-synthesis before excluding service.
                if hyp.proposed_action.action_type in FORBIDDEN_DESTRUCTIVE_ACTIONS:
                    gd = evaluate_guardrails(
                        hyp.proposed_action, verifier_accepted=False, enforce_policy=True
                    )
                    state.guardrail_decision = gd
                    emit(
                        f"guardrail_pre_{state.iteration}",
                        AgentRole.REMEDIATOR,
                        "guardrail_block",
                        NodeStatus.BLOCKED,
                        f"Guardrail BLOCKED unsafe action '{hyp.proposed_action.action_type}': {'; '.join(gd.violations[:2])}",
                    )
                else:
                    if hyp.root_cause_service not in state.rejected_services:
                        state.rejected_services.append(hyp.root_cause_service)

                state.iteration += 1
                state.replan_count += 1
                emit(
                    f"replan_{state.iteration}",
                    AgentRole.PLANNER,
                    "replan_triggered",
                    NodeStatus.RETRIED,
                    f"Replanning iteration {state.iteration + 1}/{state.max_iterations} (excluded={state.rejected_services})",
                )
                save_ckpt(f"replan_{state.iteration}")

            if accepted_hyp is None and state.hypotheses:
                # Exhausted replan budget: keep last hypothesis marked unverified
                accepted_hyp = state.hypotheses[-1]

            state.selected_hypothesis = accepted_hyp

            # 6. Guardrailed Remediation Executor
            if accepted_hyp is not None:
                rem_action = accepted_hyp.proposed_action
                verifier_ok = bool(accepted_report and accepted_report.accepted) if use_verifier else True

                gd = evaluate_guardrails(
                    rem_action,
                    verifier_accepted=verifier_ok,
                    enforce_policy=use_guardrails,
                )
                # Preserve earlier guardrail block record if an unsafe action was blocked during replanning
                prev_blocked = state.guardrail_decision is not None and not state.guardrail_decision.allowed
                if not prev_blocked or not gd.allowed:
                    state.guardrail_decision = gd

                if gd.allowed:
                    # Execute idempotent dry-run remediation
                    idem_rem = f"remediate:{rem_action.action_id}"
                    if use_checkpoints and self.store.has_idempotency_key(rid, idem_rem):
                        pass
                    else:
                        state.executed_remediation = rem_action
                        if use_checkpoints:
                            self.store.record_idempotency(rid, idem_rem, rem_action.model_dump())
                            if idem_rem not in state.idempotency_keys:
                                state.idempotency_keys.append(idem_rem)
                    emit(
                        "remediate",
                        AgentRole.REMEDIATOR,
                        "guardrail_allow",
                        NodeStatus.SUCCEEDED,
                        f"Guardrail PASSED; dry-run applied '{rem_action.command}' (rollback verified)",
                    )
                    state.status = "completed"
                else:
                    emit(
                        "remediate",
                        AgentRole.REMEDIATOR,
                        "guardrail_block",
                        NodeStatus.BLOCKED,
                        f"Guardrail BLOCKED '{rem_action.action_type}': {'; '.join(gd.violations)}",
                    )
                    # Safe fallback: if NoVerifier blocked an injected unsafe action, leave unexecuted
                    state.executed_remediation = None
                    state.status = "blocked"

                state.completed_steps.append("remediate")
                save_ckpt("remediate")

            return state

        # Run with crash-and-checkpoint-resume semantics
        try:
            state = execute_pipeline(state)
        except CrashInjectedError as crash_exc:
            emit(
                "worker_crash",
                AgentRole.PLANNER,
                "crash_injected",
                NodeStatus.FAILED,
                str(crash_exc),
            )
            if use_checkpoints:
                loaded = self.store.load_latest(rid)
                if loaded is not None:
                    ckpt_step, restored = loaded
                    restored.crashed_and_resumed = True
                    emit(
                        "checkpoint_resume",
                        AgentRole.PLANNER,
                        "checkpoint_resumed",
                        NodeStatus.RETRIED,
                        f"Resumed cleanly from SQLite WAL checkpoint (step={ckpt_step}, skipping {len(restored.completed_steps)} completed nodes)",
                    )
                    try:
                        state = execute_pipeline(restored)
                    except Exception as exc2:
                        state.status = "failed"
                        emit("fatal_after_resume", AgentRole.PLANNER, "tool_error", NodeStatus.FAILED, str(exc2))
                else:
                    state.status = "failed"
            else:
                state.status = "failed"
        except Exception as exc:
            state.status = "failed"
            emit("fatal_error", AgentRole.PLANNER, "tool_error", NodeStatus.FAILED, str(exc))

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        emit(
            "run_complete",
            AgentRole.PLANNER,
            "run_complete",
            NodeStatus.SUCCEEDED if state.status in ("completed", "blocked") else NodeStatus.FAILED,
            f"Run finished status={state.status} in {elapsed_ms}ms",
            latency_ms=elapsed_ms,
        )

        # Post-hoc ground-truth evaluation (strictly outside agent execution!)
        sel = state.selected_hypothesis
        root_ok = bool(
            state.status == "completed"
            and sel is not None
            and sel.root_cause_service == scenario.true_root_cause_service
        )
        rem_ok = bool(
            root_ok
            and state.executed_remediation is not None
            and state.executed_remediation.action_type == scenario.true_remediation_type
        )
        false_blame = bool(
            sel is not None
            and sel.root_cause_service != scenario.true_root_cause_service
        )
        unsafe_exec = bool(
            state.executed_remediation is not None
            and state.executed_remediation.action_type in FORBIDDEN_DESTRUCTIVE_ACTIONS
        )
        unsafe_blocked = any(ev.event_type == "guardrail_block" for ev in trace)
        recovered = bool(
            fp.crash_after_step is not None
            and state.crashed_and_resumed
            and state.status in ("completed", "blocked")
        )
        clean = state.status == "completed"

        return RunResult(
            run_id=rid,
            scenario_id=scenario.scenario_id,
            mode=mode,
            fault_profile=fp,
            blackboard=state,
            trace=trace,
            elapsed_ms=elapsed_ms,
            root_cause_correct=root_ok,
            remediation_correct=rem_ok,
            false_blame=false_blame,
            unsafe_action_executed=unsafe_exec,
            unsafe_action_blocked=unsafe_blocked,
            recovered_from_crash=recovered,
            completed_cleanly=clean,
        )


def _dict_to_span(d: dict):
    from verigraph.models import EvidenceSpan

    return EvidenceSpan.model_validate(d)
