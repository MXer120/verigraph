"""12 diverse, realistic multi-service production incident scenarios +
custom incident builder for live interactive runs.
"""

from __future__ import annotations

from verigraph.models import (
    DependencyEdge,
    DeployEvent,
    IncidentScenario,
    LogEntry,
    ServiceSpec,
)
from verigraph.simulator import simulate_cluster_metrics


def _build_scenario(
    *,
    scenario_id: str,
    title: str,
    category: str,
    description: str,
    alert_service: str,
    slo_p99_ms: float,
    slo_error_rate: float,
    services: list[ServiceSpec],
    edges: list[DependencyEdge],
    deploys: list[DeployEvent],
    logs: list[LogEntry],
    true_root_cause_service: str,
    true_onset_s: int,
    true_fault_type: str,
    true_remediation_type: str,
    distractor_service: str | None = None,
    inject_red_herring: bool = False,
    seed: int = 11,
) -> IncidentScenario:
    svcs = [s.model_copy(deep=True) for s in services]
    deploys_out = [d.model_copy(deep=True) for d in deploys]
    logs_out = [l.model_copy(deep=True) for l in logs]

    if inject_red_herring and distractor_service:
        for s in svcs:
            if s.name == distractor_service:
                s.config["cosmetic_noise_spike"] = True
                s.config["runtime_fault_onset_s"] = true_onset_s + 3
        # Realistic heterogeneous confounder intensity across production incidents:
        # half of incidents have intense bursty mid-tier noise + fresh deploy,
        # half have moderate symptom noise.
        severe_confounder = (seed % 2 == 1)
        rh_deploy_min = 1.2 if severe_confounder else 3.2
        rh_log_count = 6 if severe_confounder else 3
        deploys_out.append(
            DeployEvent(
                service=distractor_service,
                commit_sha="9f8e7d6-ui",
                minutes_before_alert=rh_deploy_min,
                summary=f"Cosmetic logging refactor on {distractor_service}",
                config_diff={"log_verbosity": ("INFO", "DEBUG")},
                is_red_herring=True,
            )
        )
        for k in range(rh_log_count):
            ts = true_onset_s + 3 + k * 2
            logs_out.append(
                LogEntry(
                    timestamp_s=ts,
                    service=distractor_service,
                    level="ERROR",
                    signature="UPSTREAM_TIMEOUT_WARN",
                    message=f"{distractor_service} timed out awaiting upstream RPC response",
                    span_id=f"rh-{ts}",
                )
            )

    metrics = simulate_cluster_metrics(svcs, edges, ticks=60, seed=seed)

    # Alert triggers at first tick where alert_service exceeds SLO p99 or error rate
    alert_m = metrics[alert_service]
    alert_time = true_onset_s + 3
    for i, (lat, err) in enumerate(zip(alert_m.p99_latency_ms, alert_m.error_rate)):
        if lat > slo_p99_ms or err > slo_error_rate:
            alert_time = i
            break

    return IncidentScenario(
        scenario_id=scenario_id,
        title=title,
        category=category,
        description=description,
        alert_service=alert_service,
        alert_time_s=alert_time,
        slo_p99_ms=slo_p99_ms,
        slo_error_rate=slo_error_rate,
        services=svcs,
        edges=edges,
        deploys=deploys_out,
        metrics=metrics,
        logs=sorted(logs_out, key=lambda x: x.timestamp_s),
        true_root_cause_service=true_root_cause_service,
        true_onset_s=true_onset_s,
        true_fault_type=true_fault_type,
        true_remediation_type=true_remediation_type,
        distractor_service=distractor_service,
    )


def get_scenario_catalog(inject_red_herring: bool = False) -> list[IncidentScenario]:
    """Return all 12 production incident benchmark scenarios."""
    scenarios: list[IncidentScenario] = []

    # 1. E-Commerce Checkout — DB Connection Pool Exhaustion
    scenarios.append(
        _build_scenario(
            scenario_id="inc-01-checkout-pool",
            title="Checkout Latency Cascade (DB Pool Exhaustion)",
            category="database_pool",
            description="Edge checkout gateway alerts on 504 timeouts after inventory-db connection pool was tightened during maintenance.",
            alert_service="edge-gateway",
            slo_p99_ms=260.0,
            slo_error_rate=0.05,
            services=[
                ServiceSpec(name="edge-gateway", tier="edge", replicas=6, capacity_rps=900, base_latency_ms=14, timeout_ms=420),
                ServiceSpec(name="checkout-api", tier="api", replicas=5, capacity_rps=650, base_latency_ms=22, timeout_ms=380),
                ServiceSpec(name="pricing-svc", tier="core", replicas=4, capacity_rps=520, base_latency_ms=18, timeout_ms=300),
                ServiceSpec(
                    name="inventory-db",
                    tier="data",
                    replicas=2,
                    capacity_rps=480,
                    base_latency_ms=26,
                    timeout_ms=350,
                    pool_size=8,
                    config={"pool_size": 8, "min_healthy_pool": 48, "runtime_fault_onset_s": 22},
                ),
                ServiceSpec(name="promo-cache", tier="cache", replicas=3, capacity_rps=1200, base_latency_ms=6, timeout_ms=120),
            ],
            edges=[
                DependencyEdge(caller="edge-gateway", callee="checkout-api", call_fanout=1.0, retry_multiplier=1.6),
                DependencyEdge(caller="checkout-api", callee="pricing-svc", call_fanout=1.0, retry_multiplier=1.4),
                DependencyEdge(caller="checkout-api", callee="promo-cache", call_fanout=1.0, critical=False),
                DependencyEdge(caller="pricing-svc", callee="inventory-db", call_fanout=1.2, retry_multiplier=1.8),
            ],
            deploys=[
                DeployEvent(
                    service="inventory-db",
                    commit_sha="4a12c8e",
                    minutes_before_alert=4.0,
                    summary="Reduce PgBouncer max_client_conn to 8 for memory cap",
                    config_diff={"pool_size": (64, 8)},
                )
            ],
            logs=[
                LogEntry(timestamp_s=22, service="inventory-db", level="ERROR", signature="POOL_EXHAUSTED", message="PgBouncer pool exhausted: 8/8 connections active, 142 waiting", span_id="s1"),
                LogEntry(timestamp_s=24, service="pricing-svc", level="ERROR", signature="DB_WAIT_TIMEOUT", message="Timed out acquiring connection from inventory-db after 300ms", span_id="s2"),
                LogEntry(timestamp_s=25, service="checkout-api", level="ERROR", signature="UPSTREAM_504", message="pricing-svc returned 504 Gateway Timeout", span_id="s3"),
            ],
            true_root_cause_service="inventory-db",
            true_onset_s=22,
            true_fault_type="connection_pool_exhaustion",
            true_remediation_type="increase_pool",
            distractor_service="checkout-api",
            inject_red_herring=inject_red_herring,
            seed=101,
        )
    )

    # 2. SaaS Auth — Cache Stampede after TTL expiry without singleflight
    scenarios.append(
        _build_scenario(
            scenario_id="inc-02-auth-stampede",
            title="Multi-Tenant Auth Cache Stampede",
            category="cache_stampede",
            description="Login error rate spikes globally when Redis session shard expires hot keys without singleflight request coalescing.",
            alert_service="web-portal",
            slo_p99_ms=250.0,
            slo_error_rate=0.05,
            services=[
                ServiceSpec(name="web-portal", tier="edge", replicas=6, capacity_rps=1000, base_latency_ms=12, timeout_ms=400),
                ServiceSpec(name="auth-gateway", tier="api", replicas=5, capacity_rps=700, base_latency_ms=18, timeout_ms=340),
                ServiceSpec(
                    name="session-cache",
                    tier="cache",
                    replicas=3,
                    capacity_rps=620,
                    base_latency_ms=10,
                    timeout_ms=250,
                    config={"cache_stampede_active": True, "singleflight_enabled": False, "runtime_fault_onset_s": 20},
                ),
                ServiceSpec(name="identity-store", tier="data", replicas=3, capacity_rps=550, base_latency_ms=24, timeout_ms=300),
            ],
            edges=[
                DependencyEdge(caller="web-portal", callee="auth-gateway", call_fanout=1.0, retry_multiplier=1.5),
                DependencyEdge(caller="auth-gateway", callee="session-cache", call_fanout=1.1, retry_multiplier=1.9),
                DependencyEdge(caller="session-cache", callee="identity-store", call_fanout=0.6, retry_multiplier=1.3),
            ],
            deploys=[
                DeployEvent(
                    service="session-cache",
                    commit_sha="7c201ab",
                    minutes_before_alert=5.0,
                    summary="Disable singleflight coalescing during Redis client upgrade",
                    config_diff={"singleflight_enabled": (True, False)},
                )
            ],
            logs=[
                LogEntry(timestamp_s=20, service="session-cache", level="ERROR", signature="CACHE_STAMPEDE_MISS", message="Hot key miss storm (hit_rate=0.09); singleflight_enabled=false", span_id="a1"),
                LogEntry(timestamp_s=22, service="auth-gateway", level="ERROR", signature="SESSION_TIMEOUT", message="session-cache read exceeded 250ms budget", span_id="a2"),
            ],
            true_root_cause_service="session-cache",
            true_onset_s=20,
            true_fault_type="cache_stampede",
            true_remediation_type="enable_singleflight_cache",
            distractor_service="auth-gateway",
            inject_red_herring=inject_red_herring,
            seed=102,
        )
    )

    # 3. Healthcare EHR Portal — Bad Canary Deploy Memory Leak
    scenarios.append(
        _build_scenario(
            scenario_id="inc-03-ehr-canary-leak",
            title="Clinical Records Canary Deploy Leak",
            category="bad_deploy",
            description="Patient records API exhibits monotonically rising GC pauses and 503s following a canary release of document-parser.",
            alert_service="ehr-ingress",
            slo_p99_ms=280.0,
            slo_error_rate=0.05,
            services=[
                ServiceSpec(name="ehr-ingress", tier="edge", replicas=4, capacity_rps=800, base_latency_ms=14, timeout_ms=450),
                ServiceSpec(name="records-api", tier="api", replicas=4, capacity_rps=600, base_latency_ms=20, timeout_ms=390),
                ServiceSpec(
                    name="document-parser",
                    tier="core",
                    replicas=3,
                    capacity_rps=480,
                    base_latency_ms=25,
                    timeout_ms=360,
                    config={
                        "bad_deploy_active": True,
                        "deploy_degradation_slope": 0.03,
                        "active_version": "v4.18.2-canary",
                        "previous_version": "v4.18.1",
                        "runtime_fault_onset_s": 18,
                    },
                ),
                ServiceSpec(name="audit-sink", tier="queue", replicas=2, capacity_rps=900, base_latency_ms=9, timeout_ms=180),
            ],
            edges=[
                DependencyEdge(caller="ehr-ingress", callee="records-api", call_fanout=1.0, retry_multiplier=1.5),
                DependencyEdge(caller="records-api", callee="document-parser", call_fanout=1.1, retry_multiplier=1.6),
                DependencyEdge(caller="records-api", callee="audit-sink", call_fanout=1.0, critical=False),
            ],
            deploys=[
                DeployEvent(
                    service="document-parser",
                    commit_sha="b88e21f",
                    minutes_before_alert=3.0,
                    summary="Roll out v4.18.2-canary PDF streaming buffer",
                    config_diff={"active_version": ("v4.18.1", "v4.18.2-canary")},
                )
            ],
            logs=[
                LogEntry(timestamp_s=18, service="document-parser", level="ERROR", signature="HEAP_GC_THRASH", message="v4.18.2-canary heap utilization 97.4%; Stop-The-World GC pause 410ms", span_id="e1"),
                LogEntry(timestamp_s=20, service="records-api", level="ERROR", signature="PARSER_503", message="document-parser returned 503 overloaded", span_id="e2"),
            ],
            true_root_cause_service="document-parser",
            true_onset_s=18,
            true_fault_type="bad_deploy_regression",
            true_remediation_type="rollback_deploy",
            distractor_service="records-api",
            inject_red_herring=inject_red_herring,
            seed=103,
        )
    )

    # 4. Internal Service Mesh — Expired mTLS Leaf Certificate
    scenarios.append(
        _build_scenario(
            scenario_id="inc-04-mtls-cert-expiry",
            title="Service Mesh mTLS Certificate Expiry",
            category="tls_expiry",
            description="Order fulfillment API begins rejecting 45%+ of requests with TLS handshake errors after signing-ca cert expires.",
            alert_service="fulfillment-edge",
            slo_p99_ms=260.0,
            slo_error_rate=0.05,
            services=[
                ServiceSpec(name="fulfillment-edge", tier="edge", replicas=5, capacity_rps=850, base_latency_ms=13, timeout_ms=420),
                ServiceSpec(name="shipment-router", tier="api", replicas=4, capacity_rps=640, base_latency_ms=19, timeout_ms=340),
                ServiceSpec(
                    name="carrier-bridge",
                    tier="infra",
                    replicas=3,
                    capacity_rps=520,
                    base_latency_ms=21,
                    timeout_ms=320,
                    config={"tls_cert_expired": True, "runtime_fault_onset_s": 24},
                ),
            ],
            edges=[
                DependencyEdge(caller="fulfillment-edge", callee="shipment-router", call_fanout=1.0, retry_multiplier=1.7),
                DependencyEdge(caller="shipment-router", callee="carrier-bridge", call_fanout=1.0, retry_multiplier=1.8),
            ],
            deploys=[
                DeployEvent(
                    service="carrier-bridge",
                    commit_sha="c4410d9",
                    minutes_before_alert=12.0,
                    summary="Cert-manager auto-renew skipped due to RBAC policy change",
                    config_diff={"tls_cert_expired": (False, True)},
                )
            ],
            logs=[
                LogEntry(timestamp_s=24, service="carrier-bridge", level="FATAL", signature="TLS_CERT_EXPIRED", message="x509: certificate has expired or is not yet valid on carrier-bridge", span_id="t1"),
                LogEntry(timestamp_s=26, service="shipment-router", level="ERROR", signature="HANDSHAKE_FAIL", message="mTLS handshake failed connecting to carrier-bridge", span_id="t2"),
            ],
            true_root_cause_service="carrier-bridge",
            true_onset_s=24,
            true_fault_type="tls_cert_expired",
            true_remediation_type="rotate_tls_cert",
            distractor_service="shipment-router",
            inject_red_herring=inject_red_herring,
            seed=104,
        )
    )

    # 5. IoT Telemetry Pipeline — Queue Consumer Lag Storm
    scenarios.append(
        _build_scenario(
            scenario_id="inc-05-iot-consumer-lag",
            title="IoT Ingest Queue Consumer Starvation",
            category="queue_lag",
            description="Telemetry ingestion API backs up after autoscaler misconfiguration scales stream-consumer workers down to 2.",
            alert_service="iot-ingest-edge",
            slo_p99_ms=280.0,
            slo_error_rate=0.05,
            services=[
                ServiceSpec(name="iot-ingest-edge", tier="edge", replicas=6, capacity_rps=900, base_latency_ms=11, timeout_ms=420),
                ServiceSpec(name="telemetry-broker", tier="queue", replicas=4, capacity_rps=680, base_latency_ms=16, timeout_ms=360),
                ServiceSpec(
                    name="stream-consumer",
                    tier="core",
                    replicas=2,
                    capacity_rps=500,
                    base_latency_ms=22,
                    timeout_ms=340,
                    config={"consumer_workers": 2, "min_healthy_workers": 16, "runtime_fault_onset_s": 21},
                ),
                ServiceSpec(name="tsdb-writer", tier="data", replicas=3, capacity_rps=720, base_latency_ms=18, timeout_ms=320),
            ],
            edges=[
                DependencyEdge(caller="iot-ingest-edge", callee="telemetry-broker", call_fanout=1.0, retry_multiplier=1.5),
                DependencyEdge(caller="telemetry-broker", callee="stream-consumer", call_fanout=1.1, retry_multiplier=1.6),
                DependencyEdge(caller="stream-consumer", callee="tsdb-writer", call_fanout=1.0, retry_multiplier=1.2),
            ],
            deploys=[
                DeployEvent(
                    service="stream-consumer",
                    commit_sha="d9902f1",
                    minutes_before_alert=4.5,
                    summary="Update HPA minReplicas from 16 to 2",
                    config_diff={"consumer_workers": (16, 2)},
                )
            ],
            logs=[
                LogEntry(timestamp_s=21, service="stream-consumer", level="ERROR", signature="CONSUMER_LAG_CRITICAL", message="Partition lag exceeded 48,000 msgs with only 2 active workers", span_id="q1"),
                LogEntry(timestamp_s=23, service="telemetry-broker", level="ERROR", signature="BACKPRESSURE_DROP", message="Broker ring buffer full awaiting stream-consumer acks", span_id="q2"),
            ],
            true_root_cause_service="stream-consumer",
            true_onset_s=21,
            true_fault_type="consumer_starvation",
            true_remediation_type="scale_consumers",
            distractor_service="telemetry-broker",
            inject_red_herring=inject_red_herring,
            seed=105,
        )
    )

    # 6. Video Streaming Control Plane — DNS Negative-Cache TTL Poisoning
    scenarios.append(
        _build_scenario(
            scenario_id="inc-06-dns-neg-cache",
            title="CoreDNS Negative-Cache TTL Poisoning",
            category="dns_misconfig",
            description="Playback manifest fetches fail across regions after CoreDNS negative-cache TTL was raised to 600s during failover.",
            alert_service="cdn-control",
            slo_p99_ms=260.0,
            slo_error_rate=0.05,
            services=[
                ServiceSpec(name="cdn-control", tier="edge", replicas=6, capacity_rps=950, base_latency_ms=10, timeout_ms=410),
                ServiceSpec(name="manifest-api", tier="api", replicas=5, capacity_rps=680, base_latency_ms=17, timeout_ms=340),
                ServiceSpec(
                    name="coredns-resolver",
                    tier="infra",
                    replicas=4,
                    capacity_rps=620,
                    base_latency_ms=8,
                    timeout_ms=220,
                    config={"dns_negative_ttl_s": 600, "runtime_fault_onset_s": 23},
                ),
            ],
            edges=[
                DependencyEdge(caller="cdn-control", callee="manifest-api", call_fanout=1.0, retry_multiplier=1.6),
                DependencyEdge(caller="manifest-api", callee="coredns-resolver", call_fanout=1.2, retry_multiplier=1.8),
            ],
            deploys=[
                DeployEvent(
                    service="coredns-resolver",
                    commit_sha="e710a2b",
                    minutes_before_alert=6.0,
                    summary="Increase CoreDNS negative cache TTL to 600s",
                    config_diff={"dns_negative_ttl_s": (5, 600)},
                )
            ],
            logs=[
                LogEntry(timestamp_s=23, service="coredns-resolver", level="ERROR", signature="DNS_NXDOMAIN_STALE", message="Serving cached NXDOMAIN with negative_ttl=600s for origin-media.svc", span_id="n1"),
                LogEntry(timestamp_s=25, service="manifest-api", level="ERROR", signature="ORIGIN_LOOKUP_FAIL", message="DNS resolution failed for origin-media.svc", span_id="n2"),
            ],
            true_root_cause_service="coredns-resolver",
            true_onset_s=23,
            true_fault_type="dns_negative_cache_ttl",
            true_remediation_type="reset_dns_ttl",
            distractor_service="manifest-api",
            inject_red_herring=inject_red_herring,
            seed=106,
        )
    )

    # 7. Public Developer API — Rate-Limiter Threshold Misconfiguration
    scenarios.append(
        _build_scenario(
            scenario_id="inc-07-ratelimit-misconfig",
            title="API Gateway Rate-Limiter Misconfiguration",
            category="rate_limit",
            description="Partner webhook deliveries suffer 38% HTTP 429 failures after quota-guard rate_limit_rps was accidentally set to 90.",
            alert_service="partner-edge",
            slo_p99_ms=240.0,
            slo_error_rate=0.05,
            services=[
                ServiceSpec(name="partner-edge", tier="edge", replicas=5, capacity_rps=900, base_latency_ms=11, timeout_ms=380),
                ServiceSpec(
                    name="quota-guard",
                    tier="infra",
                    replicas=4,
                    capacity_rps=620,
                    base_latency_ms=9,
                    timeout_ms=250,
                    config={"rate_limit_rps": 90.0, "runtime_fault_onset_s": 19},
                ),
                ServiceSpec(name="webhook-dispatcher", tier="core", replicas=4, capacity_rps=700, base_latency_ms=16, timeout_ms=300),
            ],
            edges=[
                DependencyEdge(caller="partner-edge", callee="quota-guard", call_fanout=1.0, retry_multiplier=1.7),
                DependencyEdge(caller="quota-guard", callee="webhook-dispatcher", call_fanout=1.0, retry_multiplier=1.2),
            ],
            deploys=[
                DeployEvent(
                    service="quota-guard",
                    commit_sha="f310cc8",
                    minutes_before_alert=2.5,
                    summary="Push global tenant rate-limit config (typo: 90 instead of 900)",
                    config_diff={"rate_limit_rps": (900.0, 90.0)},
                )
            ],
            logs=[
                LogEntry(timestamp_s=19, service="quota-guard", level="ERROR", signature="RATE_LIMIT_429_STORM", message="Token bucket rejecting legitimate traffic: limit=90 rps, demand=225 rps", span_id="r1"),
                LogEntry(timestamp_s=21, service="partner-edge", level="ERROR", signature="CLIENT_429_SPIKE", message="Elevated HTTP 429 responses returned to partner tenants", span_id="r2"),
            ],
            true_root_cause_service="quota-guard",
            true_onset_s=19,
            true_fault_type="rate_limit_misconfig",
            true_remediation_type="fix_rate_limit",
            distractor_service="webhook-dispatcher",
            inject_red_herring=inject_red_herring,
            seed=107,
        )
    )

    # 8. Analytics Warehouse — Blocking Schema Index Migration Lock
    scenarios.append(
        _build_scenario(
            scenario_id="inc-08-schema-index-lock",
            title="Non-Concurrent Index Migration Table Lock",
            category="schema_lock",
            description="Dashboard query API stalls completely after an unguarded CREATE INDEX without CONCURRENTLY locks ledger_events.",
            alert_service="analytics-edge",
            slo_p99_ms=280.0,
            slo_error_rate=0.05,
            services=[
                ServiceSpec(name="analytics-edge", tier="edge", replicas=4, capacity_rps=800, base_latency_ms=14, timeout_ms=460),
                ServiceSpec(name="query-planner", tier="api", replicas=4, capacity_rps=620, base_latency_ms=24, timeout_ms=420),
                ServiceSpec(name="metric-aggregator", tier="core", replicas=3, capacity_rps=560, base_latency_ms=21, timeout_ms=390),
                ServiceSpec(
                    name="warehouse-pg",
                    tier="data",
                    replicas=2,
                    capacity_rps=500,
                    base_latency_ms=28,
                    timeout_ms=380,
                    config={"blocking_index_lock": True, "runtime_fault_onset_s": 22},
                ),
            ],
            edges=[
                DependencyEdge(caller="analytics-edge", callee="query-planner", call_fanout=1.0, retry_multiplier=1.5),
                DependencyEdge(caller="query-planner", callee="metric-aggregator", call_fanout=1.0, retry_multiplier=1.5),
                DependencyEdge(caller="metric-aggregator", callee="warehouse-pg", call_fanout=1.1, retry_multiplier=1.7),
            ],
            deploys=[
                DeployEvent(
                    service="warehouse-pg",
                    commit_sha="108ab99",
                    minutes_before_alert=3.5,
                    summary="Run migration 2026_12_idx_events without CONCURRENTLY",
                    config_diff={"blocking_index_lock": (False, True)},
                )
            ],
            logs=[
                LogEntry(timestamp_s=22, service="warehouse-pg", level="ERROR", signature="ACCESS_EXCLUSIVE_LOCK", message="CREATE INDEX holding AccessExclusiveLock on events_tbl; 94 queries blocked", span_id="l1"),
                LogEntry(timestamp_s=24, service="metric-aggregator", level="ERROR", signature="SQL_LOCK_TIMEOUT", message="Statement canceled due to lock timeout on warehouse-pg", span_id="l2"),
            ],
            true_root_cause_service="warehouse-pg",
            true_onset_s=22,
            true_fault_type="blocking_index_lock",
            true_remediation_type="drop_blocking_index_lock",
            distractor_service="query-planner",
            inject_red_herring=inject_red_herring,
            seed=108,
        )
    )

    # 9. Search Indexing Pipeline — Deep 5-Hop Cascade (DB Pool at Leaf)
    scenarios.append(
        _build_scenario(
            scenario_id="inc-09-search-deep-cascade",
            title="5-Hop Search Ranking Deep Cascade",
            category="database_pool",
            description="Search API alerts 4 seconds after leaf feature-store pool starves under fanout amplification.",
            alert_service="search-edge",
            slo_p99_ms=290.0,
            slo_error_rate=0.05,
            services=[
                ServiceSpec(name="search-edge", tier="edge", replicas=6, capacity_rps=920, base_latency_ms=10, timeout_ms=480),
                ServiceSpec(name="query-router", tier="api", replicas=5, capacity_rps=750, base_latency_ms=14, timeout_ms=440),
                ServiceSpec(name="ranker-svc", tier="core", replicas=4, capacity_rps=620, base_latency_ms=19, timeout_ms=400),
                ServiceSpec(name="embedding-svc", tier="core", replicas=4, capacity_rps=560, base_latency_ms=18, timeout_ms=360),
                ServiceSpec(
                    name="feature-store",
                    tier="data",
                    replicas=2,
                    capacity_rps=500,
                    base_latency_ms=20,
                    timeout_ms=340,
                    pool_size=6,
                    config={"pool_size": 6, "min_healthy_pool": 48, "runtime_fault_onset_s": 20},
                ),
            ],
            edges=[
                DependencyEdge(caller="search-edge", callee="query-router", call_fanout=1.0, retry_multiplier=1.4),
                DependencyEdge(caller="query-router", callee="ranker-svc", call_fanout=1.0, retry_multiplier=1.5),
                DependencyEdge(caller="ranker-svc", callee="embedding-svc", call_fanout=1.1, retry_multiplier=1.5),
                DependencyEdge(caller="embedding-svc", callee="feature-store", call_fanout=1.2, retry_multiplier=1.7),
            ],
            deploys=[
                DeployEvent(
                    service="feature-store",
                    commit_sha="209ef44",
                    minutes_before_alert=5.0,
                    summary="Lower connection pool max_idle to 6 on feature-store",
                    config_diff={"pool_size": (64, 6)},
                )
            ],
            logs=[
                LogEntry(timestamp_s=20, service="feature-store", level="ERROR", signature="POOL_EXHAUSTED", message="Feature store pool saturated (6/6 in use, queue=188)", span_id="s91"),
                LogEntry(timestamp_s=22, service="embedding-svc", level="ERROR", signature="FEATURE_FETCH_TIMEOUT", message="Timeout reading vectors from feature-store", span_id="s92"),
                LogEntry(timestamp_s=24, service="ranker-svc", level="ERROR", signature="RANKER_DEGRADED", message="embedding-svc p99 exceeded 360ms", span_id="s93"),
            ],
            true_root_cause_service="feature-store",
            true_onset_s=20,
            true_fault_type="connection_pool_exhaustion",
            true_remediation_type="increase_pool",
            distractor_service="ranker-svc",
            inject_red_herring=inject_red_herring,
            seed=109,
        )
    )

    # 10. CI/CD Artifact Registry — Bad Deploy CPU Spin Loop
    scenarios.append(
        _build_scenario(
            scenario_id="inc-10-registry-cpu-spin",
            title="Artifact Registry Compression Loop Regression",
            category="bad_deploy",
            description="Container pulls time out after blob-compressor release introduces an unbounded zlib retry loop.",
            alert_service="registry-edge",
            slo_p99_ms=260.0,
            slo_error_rate=0.05,
            services=[
                ServiceSpec(name="registry-edge", tier="edge", replicas=5, capacity_rps=880, base_latency_ms=12, timeout_ms=420),
                ServiceSpec(name="manifest-store", tier="api", replicas=4, capacity_rps=640, base_latency_ms=17, timeout_ms=360),
                ServiceSpec(
                    name="blob-compressor",
                    tier="core",
                    replicas=3,
                    capacity_rps=520,
                    base_latency_ms=22,
                    timeout_ms=350,
                    config={
                        "bad_deploy_active": True,
                        "deploy_degradation_slope": 0.02,
                        "active_version": "v2.9.0",
                        "previous_version": "v2.8.7",
                        "runtime_fault_onset_s": 21,
                    },
                ),
                ServiceSpec(name="object-storage", tier="data", replicas=4, capacity_rps=950, base_latency_ms=15, timeout_ms=300),
            ],
            edges=[
                DependencyEdge(caller="registry-edge", callee="manifest-store", call_fanout=1.0, retry_multiplier=1.5),
                DependencyEdge(caller="manifest-store", callee="blob-compressor", call_fanout=1.0, retry_multiplier=1.6),
                DependencyEdge(caller="blob-compressor", callee="object-storage", call_fanout=1.0, retry_multiplier=1.2),
            ],
            deploys=[
                DeployEvent(
                    service="blob-compressor",
                    commit_sha="310bc12",
                    minutes_before_alert=4.0,
                    summary="Deploy blob-compressor v2.9.0 with parallel zstd chunks",
                    config_diff={"active_version": ("v2.8.7", "v2.9.0")},
                )
            ],
            logs=[
                LogEntry(timestamp_s=21, service="blob-compressor", level="ERROR", signature="CPU_SPIN_WATCHDOG", message="v2.9.0 worker stuck in compression loop; CPU 99.8%", span_id="c101"),
                LogEntry(timestamp_s=23, service="manifest-store", level="ERROR", signature="BLOB_TIMEOUT", message="blob-compressor timed out streaming layer digest", span_id="c102"),
            ],
            true_root_cause_service="blob-compressor",
            true_onset_s=21,
            true_fault_type="bad_deploy_regression",
            true_remediation_type="rollback_deploy",
            distractor_service="manifest-store",
            inject_red_herring=inject_red_herring,
            seed=110,
        )
    )

    # 11. Messaging Push Gateway — Cache Stampede on Device Token Store
    scenarios.append(
        _build_scenario(
            scenario_id="inc-11-push-token-stampede",
            title="Mobile Push Gateway Token Cache Stampede",
            category="cache_stampede",
            description="Push notification delivery stalls during peak broadcast when device-token-cache loses singleflight protection.",
            alert_service="push-ingress",
            slo_p99_ms=250.0,
            slo_error_rate=0.05,
            services=[
                ServiceSpec(name="push-ingress", tier="edge", replicas=6, capacity_rps=940, base_latency_ms=11, timeout_ms=400),
                ServiceSpec(name="fanout-router", tier="api", replicas=5, capacity_rps=700, base_latency_ms=16, timeout_ms=340),
                ServiceSpec(
                    name="device-token-cache",
                    tier="cache",
                    replicas=3,
                    capacity_rps=600,
                    base_latency_ms=9,
                    timeout_ms=260,
                    config={"cache_stampede_active": True, "singleflight_enabled": False, "runtime_fault_onset_s": 22},
                ),
                ServiceSpec(name="device-registry-db", tier="data", replicas=3, capacity_rps=560, base_latency_ms=21, timeout_ms=320),
            ],
            edges=[
                DependencyEdge(caller="push-ingress", callee="fanout-router", call_fanout=1.0, retry_multiplier=1.5),
                DependencyEdge(caller="fanout-router", callee="device-token-cache", call_fanout=1.1, retry_multiplier=1.8),
                DependencyEdge(caller="device-token-cache", callee="device-registry-db", call_fanout=0.7, retry_multiplier=1.3),
            ],
            deploys=[
                DeployEvent(
                    service="device-token-cache",
                    commit_sha="411de55",
                    minutes_before_alert=5.5,
                    summary="Hotfix cache key prefix; singleflight flag omitted",
                    config_diff={"singleflight_enabled": (True, False)},
                )
            ],
            logs=[
                LogEntry(timestamp_s=22, service="device-token-cache", level="ERROR", signature="CACHE_STAMPEDE_MISS", message="Broadcast flush triggered 14k concurrent misses; singleflight=false", span_id="p111"),
                LogEntry(timestamp_s=24, service="fanout-router", level="ERROR", signature="TOKEN_FETCH_504", message="device-token-cache p99 jumped above 300ms", span_id="p112"),
            ],
            true_root_cause_service="device-token-cache",
            true_onset_s=22,
            true_fault_type="cache_stampede",
            true_remediation_type="enable_singleflight_cache",
            distractor_service="fanout-router",
            inject_red_herring=inject_red_herring,
            seed=111,
        )
    )

    # 12. Multi-Branch Logistics Diamond Topology — Confounding Branch + True Leaf Lock
    scenarios.append(
        _build_scenario(
            scenario_id="inc-12-diamond-lock",
            title="Diamond-Topology Logistics Lock Cascade",
            category="schema_lock",
            description="Dispatch gateway stalls across two parallel branches; only the route-ledger-db branch has a blocking migration lock while weather-proxy has benign latency noise.",
            alert_service="dispatch-gateway",
            slo_p99_ms=285.0,
            slo_error_rate=0.05,
            services=[
                ServiceSpec(name="dispatch-gateway", tier="edge", replicas=6, capacity_rps=900, base_latency_ms=13, timeout_ms=460),
                ServiceSpec(name="route-optimizer", tier="api", replicas=4, capacity_rps=620, base_latency_ms=18, timeout_ms=400),
                ServiceSpec(
                    name="weather-proxy",
                    tier="core",
                    replicas=3,
                    capacity_rps=650,
                    base_latency_ms=17,
                    timeout_ms=300,
                    config={"cosmetic_noise_spike": True, "runtime_fault_onset_s": 24},
                ),
                ServiceSpec(
                    name="route-ledger-db",
                    tier="data",
                    replicas=2,
                    capacity_rps=510,
                    base_latency_ms=25,
                    timeout_ms=380,
                    config={"blocking_index_lock": True, "runtime_fault_onset_s": 20},
                ),
            ],
            edges=[
                DependencyEdge(caller="dispatch-gateway", callee="route-optimizer", call_fanout=1.0, retry_multiplier=1.6),
                DependencyEdge(caller="dispatch-gateway", callee="weather-proxy", call_fanout=0.8, critical=False),
                DependencyEdge(caller="route-optimizer", callee="route-ledger-db", call_fanout=1.1, retry_multiplier=1.8),
            ],
            deploys=[
                DeployEvent(
                    service="weather-proxy",
                    commit_sha="512aa01",
                    minutes_before_alert=1.0,
                    summary="Switch weather-proxy timeout metric bucket labels",
                    config_diff={"metric_buckets": ("v1", "v2")},
                    is_red_herring=True,
                ),
                DeployEvent(
                    service="route-ledger-db",
                    commit_sha="512ff88",
                    minutes_before_alert=4.0,
                    summary="Apply blocking index migration on route_assignments",
                    config_diff={"blocking_index_lock": (False, True)},
                ),
            ],
            logs=[
                LogEntry(timestamp_s=20, service="route-ledger-db", level="ERROR", signature="ACCESS_EXCLUSIVE_LOCK", message="Blocking ALTER/INDEX lock held on route_assignments; 112 queries queued", span_id="d121"),
                LogEntry(timestamp_s=23, service="route-optimizer", level="ERROR", signature="LEDGER_QUERY_STALL", message="route-ledger-db queries exceeding 380ms lock wait", span_id="d122"),
                LogEntry(timestamp_s=24, service="weather-proxy", level="WARN", signature="WEATHER_CACHE_MISS", message="Non-critical weather-proxy latency jitter +38ms", span_id="d123"),
            ],
            true_root_cause_service="route-ledger-db",
            true_onset_s=20,
            true_fault_type="blocking_index_lock",
            true_remediation_type="drop_blocking_index_lock",
            distractor_service="weather-proxy",
            inject_red_herring=inject_red_herring,
            seed=112,
        )
    )

    return scenarios


def get_scenario_by_id(
    scenario_id: str, inject_red_herring: bool = False
) -> IncidentScenario:
    for s in get_scenario_catalog(inject_red_herring=inject_red_herring):
        if s.scenario_id == scenario_id:
            return s
    raise KeyError(f"Unknown scenario_id: {scenario_id}")


def build_custom_scenario(
    title: str,
    alert_service: str,
    suspect_service: str,
    fault_kind: str,
    log_snippet: str = "",
) -> IncidentScenario:
    """Build a runnable custom incident scenario from user/judge live input."""
    fault_map = {
        "connection_pool_exhaustion": (
            {"pool_size": 8, "min_healthy_pool": 48, "runtime_fault_onset_s": 20},
            "POOL_EXHAUSTED",
            "increase_pool",
        ),
        "cache_stampede": (
            {"cache_stampede_active": True, "singleflight_enabled": False, "runtime_fault_onset_s": 20},
            "CACHE_STAMPEDE_MISS",
            "enable_singleflight_cache",
        ),
        "bad_deploy_regression": (
            {
                "bad_deploy_active": True,
                "deploy_degradation_slope": 0.025,
                "active_version": "v-custom-canary",
                "previous_version": "v-custom-stable",
                "runtime_fault_onset_s": 20,
            },
            "HEAP_GC_THRASH",
            "rollback_deploy",
        ),
        "tls_cert_expired": (
            {"tls_cert_expired": True, "runtime_fault_onset_s": 20},
            "TLS_CERT_EXPIRED",
            "rotate_tls_cert",
        ),
        "blocking_index_lock": (
            {"blocking_index_lock": True, "runtime_fault_onset_s": 20},
            "ACCESS_EXCLUSIVE_LOCK",
            "drop_blocking_index_lock",
        ),
    }
    cfg, sig, rem = fault_map.get(fault_kind, fault_map["connection_pool_exhaustion"])
    alert_name = alert_service.strip() or "edge-api"
    root_name = suspect_service.strip() or "core-db"
    if root_name == alert_name:
        root_name = f"{alert_name}-backend"
    mid_name = "app-service" if alert_name != "app-service" and root_name != "app-service" else "router-service"

    services = [
        ServiceSpec(name=alert_name, tier="edge", replicas=5, capacity_rps=880, base_latency_ms=12, timeout_ms=420),
        ServiceSpec(name=mid_name, tier="api", replicas=4, capacity_rps=660, base_latency_ms=18, timeout_ms=360),
        ServiceSpec(name=root_name, tier="data", replicas=3, capacity_rps=520, base_latency_ms=22, timeout_ms=340, config=dict(cfg)),
    ]
    edges = [
        DependencyEdge(caller=alert_name, callee=mid_name, call_fanout=1.0, retry_multiplier=1.5),
        DependencyEdge(caller=mid_name, callee=root_name, call_fanout=1.1, retry_multiplier=1.7),
    ]
    deploys = [
        DeployEvent(
            service=root_name,
            commit_sha="custom01",
            minutes_before_alert=3.0,
            summary=f"Recent configuration/deploy change on {root_name}",
            config_diff={"change": ("baseline", fault_kind)},
        )
    ]
    logs = [
        LogEntry(
            timestamp_s=20,
            service=root_name,
            level="ERROR",
            signature=sig,
            message=log_snippet.strip() or f"Custom fault signal detected on {root_name}: {fault_kind}",
            span_id="cust-1",
        ),
        LogEntry(
            timestamp_s=22,
            service=mid_name,
            level="ERROR",
            signature="UPSTREAM_504",
            message=f"Upstream timeout calling {root_name}",
            span_id="cust-2",
        ),
    ]
    return _build_scenario(
        scenario_id="inc-custom-live",
        title=title.strip() or f"Custom Incident on {alert_name}",
        category=fault_kind,
        description=f"User-defined incident scenario targeting {alert_name} -> {mid_name} -> {root_name}.",
        alert_service=alert_name,
        slo_p99_ms=260.0,
        slo_error_rate=0.05,
        services=services,
        edges=edges,
        deploys=deploys,
        logs=logs,
        true_root_cause_service=root_name,
        true_onset_s=20,
        true_fault_type=fault_kind,
        true_remediation_type=rem,
        distractor_service=mid_name,
        inject_red_herring=False,
        seed=999,
    )
