"""Zero-dependency HTTP API & static console server for VeriGraph.
Serves the live web UI from `web/` and exposes JSON endpoints backed by
SQLite WAL checkpoints.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from verigraph.agents import BYOKLLMAdvisor
from verigraph.models import FaultProfile, OrchestratorMode
from verigraph.orchestrator import VeriGraphOrchestrator
from verigraph.resilience import CheckpointStore
from verigraph.scenarios import (
    build_custom_scenario,
    get_scenario_by_id,
    get_scenario_catalog,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = REPO_ROOT / "web"
BENCH_SUMMARY = REPO_ROOT / "benchmarks" / "results" / "summary.json"
DB_PATH = REPO_ROOT / "verigraph_checkpoints.sqlite3"


def make_handler(store: CheckpointStore):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            return

        def _send_json(self, obj: object, status: int = 200) -> None:
            body = json.dumps(obj).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)

        def do_OPTIONS(self) -> None:
            self.send_response(HTTPStatus.NO_CONTENT)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.end_headers()

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/api/health":
                self._send_json({"ok": True, "engine": "verigraph-python", "wal_db": str(DB_PATH.name)})
                return

            if path == "/api/scenarios":
                catalog = get_scenario_catalog(inject_red_herring=False)
                self._send_json(
                    [
                        {
                            "scenario_id": s.scenario_id,
                            "title": s.title,
                            "category": s.category,
                            "description": s.description,
                            "alert_service": s.alert_service,
                            "slo_p99_ms": s.slo_p99_ms,
                            "slo_error_rate": s.slo_error_rate,
                            "services": [x.model_dump() for x in s.services],
                            "edges": [e.model_dump() for e in s.edges],
                        }
                        for s in catalog
                    ]
                )
                return

            if path == "/api/benchmarks":
                if BENCH_SUMMARY.exists():
                    self._send_json(json.loads(BENCH_SUMMARY.read_text(encoding="utf-8")))
                else:
                    self._send_json({"available": False})
                return

            if path == "/api/runs":
                self._send_json(store.list_runs())
                return

            # Static files from web/
            rel = "index.html" if path in ("/", "") else path.lstrip("/")
            target = (WEB_DIR / rel).resolve()
            if not str(target).startswith(str(WEB_DIR.resolve())) or not target.is_file():
                self.send_error(HTTPStatus.NOT_FOUND, "Not found")
                return
            ctype, _ = mimetypes.guess_type(str(target))
            data = target.read_bytes()
            if rel == "index.html":
                data = data.replace(
                    b"</head>",
                    b'  <meta name="verigraph-backend" content="python" />\n</head>',
                    1,
                )
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", ctype or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
            try:
                body = json.loads(raw)
            except json.JSONDecodeError:
                self._send_json({"error": "Invalid JSON body"}, status=400)
                return

            llm_cfg = body.get("llm") or {}
            advisor = BYOKLLMAdvisor(
                base_url=llm_cfg.get("base_url"),
                api_key=llm_cfg.get("api_key"),
                model=llm_cfg.get("model") or "gpt-4o-mini",
            )
            orch = VeriGraphOrchestrator(checkpoint_store=store, advisor=advisor)

            if parsed.path == "/api/run":
                scenario_id = body.get("scenario_id", "inc-01-checkout-pool")
                mode = OrchestratorMode(body.get("mode", "verigraph_full"))
                fp = FaultProfile(
                    tool_failure_rate=float(body.get("tool_failure_rate", 0.0)),
                    inject_red_herring=bool(body.get("inject_red_herring", False)),
                    crash_after_step=body.get("crash_after_step"),
                    inject_unsafe_action=bool(body.get("inject_unsafe_action", False)),
                    seed=int(body.get("seed", 42)),
                )
                scenario = get_scenario_by_id(
                    scenario_id, inject_red_herring=fp.inject_red_herring
                )
                result = orch.run(scenario, mode=mode, fault_profile=fp)
                payload = result.model_dump()
                payload["scenario"] = {
                    "scenario_id": scenario.scenario_id,
                    "title": scenario.title,
                    "alert_service": scenario.alert_service,
                    "slo_p99_ms": scenario.slo_p99_ms,
                    "slo_error_rate": scenario.slo_error_rate,
                    "services": [s.model_dump() for s in scenario.services],
                    "edges": [e.model_dump() for e in scenario.edges],
                    "metrics": {k: v.model_dump() for k, v in scenario.metrics.items()},
                }
                self._send_json(payload)
                return

            if parsed.path == "/api/run/custom":
                scenario = build_custom_scenario(
                    title=body.get("title", "Custom Production Incident"),
                    alert_service=body.get("alert_service", "edge-api"),
                    suspect_service=body.get("suspect_service", "core-db"),
                    fault_kind=body.get("fault_kind", "connection_pool_exhaustion"),
                    log_snippet=body.get("log_snippet", ""),
                )
                mode = OrchestratorMode(body.get("mode", "verigraph_full"))
                fp = FaultProfile(
                    tool_failure_rate=float(body.get("tool_failure_rate", 0.0)),
                    inject_red_herring=False,
                    crash_after_step=body.get("crash_after_step"),
                    inject_unsafe_action=bool(body.get("inject_unsafe_action", False)),
                    seed=int(body.get("seed", 42)),
                )
                result = orch.run(scenario, mode=mode, fault_profile=fp)
                payload = result.model_dump()
                payload["scenario"] = {
                    "scenario_id": scenario.scenario_id,
                    "title": scenario.title,
                    "alert_service": scenario.alert_service,
                    "slo_p99_ms": scenario.slo_p99_ms,
                    "slo_error_rate": scenario.slo_error_rate,
                    "services": [s.model_dump() for s in scenario.services],
                    "edges": [e.model_dump() for e in scenario.edges],
                    "metrics": {k: v.model_dump() for k, v in scenario.metrics.items()},
                }
                self._send_json(payload)
                return

            self._send_json({"error": "Unknown endpoint"}, status=404)

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description="Run VeriGraph Console & API Server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()

    store = CheckpointStore(DB_PATH)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(store))
    print(f"VeriGraph live console running at http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        store.close()


if __name__ == "__main__":
    main()
