"""Export benchmarks/results/summary.json to web/benchmark_data.js and print regime tables."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SUMMARY = ROOT / "benchmarks" / "results" / "summary.json"
WEB_OUT = ROOT / "web" / "benchmark_data.js"


def main() -> None:
    data = json.loads(SUMMARY.read_text(encoding="utf-8"))
    WEB_OUT.write_text(
        "window.VERIGRAPH_BENCHMARKS = " + json.dumps(data) + ";\n",
        encoding="utf-8",
    )
    print(f"Wrote {WEB_OUT} ({WEB_OUT.stat().st_size} bytes)")
    print(f"Total trials: {data['total_trials_executed']} in {data['wall_time_s']}s")
    for rk, rv in data["regimes"].items():
        print(f"\n[{rk}] {rv['label']}")
        for m in ("monolith", "naive_multi", "no_verifier", "verigraph_full"):
            rm = rv["modes"][m]
            print(
                f"  {m:15s} | RC={rm['root_cause_acc']['pct']:6.2f}% "
                f"| Rem={rm['remediation_acc']['pct']:6.2f}% "
                f"| Comp={rm['completion_rate']['pct']:6.2f}% "
                f"| FalseBlame={rm['false_blame_rate']['pct']:6.2f}% "
                f"| Unsafe={rm['unsafe_leakage_rate']['pct']:5.1f}% "
                f"| Crash={rm['crash_recovery_rate']['pct']:5.1f}% "
                f"| Retries={rm['avg_retries']:.2f} "
                f"| Replans={rm['avg_replans']:.2f}"
            )
    print("\n[OVERALL]")
    for m in ("monolith", "naive_multi", "no_verifier", "verigraph_full"):
        om = data["overall"]["modes"][m]
        print(
            f"  {m:15s} | RC={om['root_cause_acc']['pct']:6.2f}% CI={om['root_cause_acc']['ci95']} "
            f"| Rem={om['remediation_acc']['pct']:6.2f}% CI={om['remediation_acc']['ci95']} "
            f"| FB={om['false_blame_rate']['pct']:6.2f}% "
            f"| Unsafe={om['unsafe_leakage_rate']['pct']:5.2f}% "
            f"| p50={om['latency_ms_median']}ms p95={om['latency_ms_p95']}ms"
        )
    print("\n[OVERALL MCNEMAR vs VERIGRAPH]")
    for b, mc in data["overall"]["mcnemar_vs_verigraph"].items():
        print(f"  vs {b:12s} | RC={mc['root_cause']} | Rem={mc['remediation']}")


if __name__ == "__main__":
    main()
