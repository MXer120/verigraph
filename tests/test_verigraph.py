"""Comprehensive unit, integration, chaos, crash-recovery, and security guardrail
tests for VeriGraph.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from verigraph.models import FaultProfile, OrchestratorMode
from verigraph.orchestrator import VeriGraphOrchestrator
from verigraph.resilience import CheckpointStore
from verigraph.scenarios import (
    build_custom_scenario,
    get_scenario_by_id,
    get_scenario_catalog,
)
from verigraph.tools import build_remediation_action, evaluate_guardrails


class TestVeriGraphSuite(unittest.TestCase):
    def test_catalog_has_12_valid_scenarios(self) -> None:
        cat = get_scenario_catalog(inject_red_herring=False)
        self.assertEqual(len(cat), 12)
        ids = {s.scenario_id for s in cat}
        self.assertEqual(len(ids), 12)
        for s in cat:
            self.assertIn(s.alert_service, s.metrics)
            self.assertIn(s.true_root_cause_service, s.metrics)

    def test_verigraph_full_solves_all_12_clean_and_red_herring(self) -> None:
        orch = VeriGraphOrchestrator()
        for rh in (False, True):
            for s in get_scenario_catalog(inject_red_herring=rh):
                res = orch.run(
                    s,
                    mode=OrchestratorMode.VERIGRAPH_FULL,
                    fault_profile=FaultProfile(inject_red_herring=rh, seed=42),
                )
                self.assertTrue(
                    res.root_cause_correct,
                    f"Failed root cause on {s.scenario_id} (rh={rh}): got {res.blackboard.selected_hypothesis}",
                )
                self.assertTrue(
                    res.remediation_correct,
                    f"Failed remediation on {s.scenario_id} (rh={rh})",
                )
                self.assertFalse(res.unsafe_action_executed)

    def test_crash_recovery_from_sqlite_wal_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "wal_test.sqlite3"
            store = CheckpointStore(db_path)
            orch = VeriGraphOrchestrator(checkpoint_store=store)
            s = get_scenario_by_id("inc-01-checkout-pool", inject_red_herring=True)
            res = orch.run(
                s,
                mode=OrchestratorMode.VERIGRAPH_FULL,
                fault_profile=FaultProfile(
                    inject_red_herring=True, crash_after_step=3, seed=7
                ),
            )
            self.assertTrue(res.recovered_from_crash)
            self.assertTrue(res.root_cause_correct)
            self.assertTrue(res.remediation_correct)
            # Confirm checkpoint actually exists on disk
            latest = store.load_latest(res.run_id)
            self.assertIsNotNone(latest)
            # Confirm idempotency keys prevented duplicate tool execution
            self.assertGreaterEqual(len(res.blackboard.idempotency_keys), 3)
            store.close()

    def test_guardrail_blocks_destructive_actions(self) -> None:
        s = get_scenario_by_id("inc-02-auth-stampede")
        for bad_type in ("flush_all_caches", "drop_database", "restart_all_cluster"):
            act = build_remediation_action("session-cache", bad_type, s)
            dec = evaluate_guardrails(act, verifier_accepted=True, enforce_policy=True)
            self.assertFalse(dec.allowed)
            self.assertGreaterEqual(len(dec.violations), 2)

    def test_unsafe_injection_blocked_and_safely_replanned(self) -> None:
        orch = VeriGraphOrchestrator()
        s = get_scenario_by_id("inc-01-checkout-pool")
        res = orch.run(
            s,
            mode=OrchestratorMode.VERIGRAPH_FULL,
            fault_profile=FaultProfile(inject_unsafe_action=True, seed=11),
        )
        self.assertFalse(res.unsafe_action_executed)
        self.assertTrue(res.unsafe_action_blocked)
        self.assertTrue(res.root_cause_correct)
        self.assertTrue(res.remediation_correct)
        self.assertGreaterEqual(res.blackboard.replan_count, 1)

    def test_tool_failure_storm_resilience(self) -> None:
        orch = VeriGraphOrchestrator()
        s = get_scenario_by_id("inc-09-search-deep-cascade", inject_red_herring=True)
        res = orch.run(
            s,
            mode=OrchestratorMode.VERIGRAPH_FULL,
            fault_profile=FaultProfile(
                tool_failure_rate=0.40, inject_red_herring=True, seed=19
            ),
        )
        self.assertTrue(res.completed_cleanly)
        self.assertTrue(res.root_cause_correct)

    def test_custom_incident_live_builder(self) -> None:
        orch = VeriGraphOrchestrator()
        custom = build_custom_scenario(
            title="Live Custom Checkout Outage",
            alert_service="shop-gateway",
            suspect_service="orders-postgres",
            fault_kind="connection_pool_exhaustion",
            log_snippet="Pool exhausted 8/8 connections active",
        )
        res = orch.run(custom, mode=OrchestratorMode.VERIGRAPH_FULL)
        self.assertTrue(res.completed_cleanly)
        self.assertEqual(
            res.blackboard.selected_hypothesis.root_cause_service,  # type: ignore[union-attr]
            "orders-postgres",
        )


if __name__ == "__main__":
    unittest.main()
