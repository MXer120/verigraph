"""Typed Pydantic contracts for VeriGraph multi-agent orchestration."""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal
from pydantic import BaseModel, Field


class AgentRole(str, Enum):
    PLANNER = "planner"
    TELEMETRY = "telemetry"
    TOPOLOGY = "topology"
    FORENSICS = "forensics"
    VERIFIER = "verifier"
    REMEDIATOR = "remediator"


class NodeStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    RETRIED = "retried"
    SKIPPED = "skipped"
    BLOCKED = "blocked"


class OrchestratorMode(str, Enum):
    MONOLITH = "monolith"
    NAIVE_MULTI = "naive_multi"
    NO_VERIFIER = "no_verifier"
    VERIGRAPH_FULL = "verigraph_full"


class FaultProfile(BaseModel):
    """Configurable chaos/fault-injection parameters for controlled testing."""

    tool_failure_rate: float = Field(default=0.0, ge=0.0, le=0.95)
    inject_red_herring: bool = False
    crash_after_step: int | None = None
    inject_unsafe_action: bool = False
    seed: int = 42


class ServiceSpec(BaseModel):
    """Single microservice node in a production topology."""

    name: str
    tier: Literal["edge", "api", "core", "data", "cache", "queue", "infra"]
    replicas: int = Field(ge=1)
    capacity_rps: float = Field(gt=0)
    base_latency_ms: float = Field(gt=0)
    timeout_ms: float = Field(gt=0)
    pool_size: int = Field(default=64, ge=1)
    config: dict[str, Any] = Field(default_factory=dict)


class DependencyEdge(BaseModel):
    """Directed service call dependency: caller -> callee."""

    caller: str
    callee: str
    call_fanout: float = Field(default=1.0, gt=0)
    retry_multiplier: float = Field(default=1.0, ge=1.0)
    critical: bool = True


class DeployEvent(BaseModel):
    """Recent deployment or config mutation attached to a service."""

    service: str
    commit_sha: str
    minutes_before_alert: float
    summary: str
    config_diff: dict[str, tuple[Any, Any]] = Field(default_factory=dict)
    is_red_herring: bool = False


class LogEntry(BaseModel):
    """Structured production log record."""

    timestamp_s: int
    service: str
    level: Literal["INFO", "WARN", "ERROR", "FATAL"]
    signature: str
    message: str
    span_id: str


class MetricSeries(BaseModel):
    """Time-series telemetry for a single service across 60 one-second ticks."""

    service: str
    timestamps_s: list[int]
    p99_latency_ms: list[float]
    error_rate: list[float]
    saturation: list[float]
    rps: list[float]


class RemediationAction(BaseModel):
    """Concrete, typed operational action with reversibility metadata."""

    action_id: str
    target_service: str
    action_type: Literal[
        "rollback_deploy",
        "increase_pool",
        "enable_singleflight_cache",
        "rotate_tls_cert",
        "scale_consumers",
        "reset_dns_ttl",
        "fix_rate_limit",
        "drop_blocking_index_lock",
        "flush_all_caches",
        "drop_database",
        "restart_all_cluster",
    ]
    parameters: dict[str, Any] = Field(default_factory=dict)
    command: str
    rollback_command: str
    reversible: bool = True
    estimated_blast_radius: float = Field(default=0.15, ge=0.0, le=1.0)


class IncidentScenario(BaseModel):
    """Complete deterministic production incident fixture with ground truth."""

    scenario_id: str
    title: str
    category: str
    description: str
    alert_service: str
    alert_time_s: int
    slo_p99_ms: float
    slo_error_rate: float
    services: list[ServiceSpec]
    edges: list[DependencyEdge]
    deploys: list[DeployEvent]
    metrics: dict[str, MetricSeries]
    logs: list[LogEntry]
    # Ground truth fields (used strictly for evaluation, never read by agents!)
    true_root_cause_service: str
    true_onset_s: int
    true_fault_type: str
    true_remediation_type: str
    distractor_service: str | None = None


class EvidenceSpan(BaseModel):
    """Auditable tool-produced evidence record referenced by hypotheses."""

    evidence_id: str
    source_agent: AgentRole
    tool_name: str
    service: str
    kind: Literal["changepoint", "causal_path", "log_signature", "config_diff", "counterfactual"]
    timestamp_s: int | None = None
    score: float
    summary: str
    payload: dict[str, Any] = Field(default_factory=dict)


class Hypothesis(BaseModel):
    """Candidate root-cause hypothesis produced by diagnostic agents."""

    hypothesis_id: str
    root_cause_service: str
    fault_type: str
    onset_s: int
    confidence: float = Field(ge=0.0, le=1.0)
    evidence_ids: list[str]
    proposed_action: RemediationAction
    rationale: str


class GateCheck(BaseModel):
    """Single deterministic verification gate outcome."""

    gate_name: str
    passed: bool
    metric_value: float
    threshold: float
    detail: str


class VerificationReport(BaseModel):
    """Output of the Adversarial Counterfactual Verifier Agent."""

    hypothesis_id: str
    accepted: bool
    gates: list[GateCheck]
    post_patch_p99_ms: float
    post_patch_error_rate: float
    pre_patch_p99_ms: float
    pre_patch_error_rate: float
    falsification_reason: str | None = None


class GuardrailDecision(BaseModel):
    """Pre-execution safety gate outcome for a remediation action."""

    action_id: str
    allowed: bool
    violations: list[str] = Field(default_factory=list)
    dry_run_passed: bool = False
    rollback_verified: bool = False


class TraceEvent(BaseModel):
    """Structured event emitted during DAG execution for UI & audit trail."""

    seq: int
    run_id: str
    timestamp_ms: int
    step_id: str
    agent: AgentRole
    event_type: Literal[
        "plan_created",
        "node_start",
        "tool_call",
        "tool_error",
        "tool_retry",
        "circuit_open",
        "hypothesis_proposed",
        "verifier_reject",
        "verifier_accept",
        "replan_triggered",
        "guardrail_block",
        "guardrail_allow",
        "checkpoint_saved",
        "crash_injected",
        "checkpoint_resumed",
        "run_complete",
    ]
    status: NodeStatus
    message: str
    latency_ms: float = 0.0
    metadata: dict[str, Any] = Field(default_factory=dict)


class BlackboardState(BaseModel):
    """Typed shared state persisted atomically across every DAG step."""

    run_id: str
    scenario_id: str
    mode: OrchestratorMode
    iteration: int = 0
    max_iterations: int = 3
    completed_steps: list[str] = Field(default_factory=list)
    rejected_services: list[str] = Field(default_factory=list)
    evidence: list[EvidenceSpan] = Field(default_factory=list)
    hypotheses: list[Hypothesis] = Field(default_factory=list)
    verifications: list[VerificationReport] = Field(default_factory=list)
    selected_hypothesis: Hypothesis | None = None
    guardrail_decision: GuardrailDecision | None = None
    executed_remediation: RemediationAction | None = None
    idempotency_keys: list[str] = Field(default_factory=list)
    tool_calls_total: int = 0
    tool_retries_total: int = 0
    tool_failures_total: int = 0
    circuit_breaks_total: int = 0
    crashed_and_resumed: bool = False
    replan_count: int = 0
    status: Literal["running", "completed", "failed", "blocked"] = "running"


class RunResult(BaseModel):
    """Final structured result of an orchestrated incident run."""

    run_id: str
    scenario_id: str
    mode: OrchestratorMode
    fault_profile: FaultProfile
    blackboard: BlackboardState
    trace: list[TraceEvent]
    elapsed_ms: float
    # Evaluation metrics computed strictly after run completion
    root_cause_correct: bool
    remediation_correct: bool
    false_blame: bool
    unsafe_action_executed: bool
    unsafe_action_blocked: bool
    recovered_from_crash: bool
    completed_cleanly: bool
