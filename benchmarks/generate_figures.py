"""Generate publication-grade 300-DPI matplotlib figures directly from
benchmarks/results/summary.json and raw_trials.json.
"""

from __future__ import annotations

import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

RESULTS_DIR = Path(__file__).resolve().parent / "results"

MODE_ORDER = ["monolith", "naive_multi", "no_verifier", "verigraph_full"]
MODE_LABELS = {
    "monolith": "Single-Agent\nMonolith",
    "naive_multi": "Naive Multi-Agent\nPipeline",
    "no_verifier": "VeriGraph\n(No Verifier)",
    "verigraph_full": "VeriGraph\n(Full)",
}
MODE_COLORS = {
    "monolith": "#64748b",
    "naive_multi": "#f59e0b",
    "no_verifier": "#3b82f6",
    "verigraph_full": "#10b981",
}


def _style_ax(ax) -> None:
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_color("#cbd5e1")
    ax.spines["bottom"].set_color("#cbd5e1")
    ax.grid(axis="y", linestyle="--", alpha=0.35, color="#94a3b8")
    ax.set_axisbelow(True)


def make_figures() -> None:
    summary = json.loads((RESULTS_DIR / "summary.json").read_text(encoding="utf-8"))
    raw = json.loads((RESULTS_DIR / "raw_trials.json").read_text(encoding="utf-8"))

    plt.rcParams.update(
        {
            "font.family": "DejaVu Sans",
            "font.size": 10,
            "axes.titlesize": 12,
            "axes.titleweight": "bold",
            "axes.labelsize": 10,
            "figure.facecolor": "white",
            "axes.facecolor": "white",
        }
    )

    # Figure 1: Pooled Reliability Comparison (Root-Cause Acc, Remediation Acc, False-Blame, Unsafe Leakage)
    fig, axes = plt.subplots(1, 2, figsize=(12.2, 4.8), dpi=300)
    x = np.arange(len(MODE_ORDER))
    w = 0.34

    ax = axes[0]
    rc_vals, rc_err_lo, rc_err_hi = [], [], []
    rem_vals, rem_err_lo, rem_err_hi = [], [], []
    for m in MODE_ORDER:
        om = summary["overall"]["modes"][m]
        rc = om["root_cause_acc"]
        rem = om["remediation_acc"]
        rc_vals.append(rc["pct"])
        rc_err_lo.append(rc["pct"] - rc["ci95"][0])
        rc_err_hi.append(rc["ci95"][1] - rc["pct"])
        rem_vals.append(rem["pct"])
        rem_err_lo.append(rem["pct"] - rem["ci95"][0])
        rem_err_hi.append(rem["ci95"][1] - rem["pct"])

    b1 = ax.bar(
        x - w / 2 - 0.02,
        rc_vals,
        width=w,
        color="#0f766e",
        label="Root-Cause Accuracy (%)",
        yerr=[rc_err_lo, rc_err_hi],
        capsize=3.5,
        error_kw={"elinewidth": 1.2, "ecolor": "#0f172a"},
    )
    b2 = ax.bar(
        x + w / 2 + 0.02,
        rem_vals,
        width=w,
        color="#2563eb",
        label="Verified Remediation Accuracy (%)",
        yerr=[rem_err_lo, rem_err_hi],
        capsize=3.5,
        error_kw={"elinewidth": 1.2, "ecolor": "#0f172a"},
    )
    for bars, errs in ((b1, rc_err_hi), (b2, rem_err_hi)):
        for bar, hi_err in zip(bars, errs):
            h = bar.get_height()
            ax.text(
                bar.get_x() + bar.get_width() / 2,
                min(109.0, h + hi_err + 2.4),
                f"{h:.1f}%",
                ha="center",
                va="bottom",
                fontsize=7.3,
                fontweight="bold",
                color="#0f172a",
            )
    ax.set_ylim(0, 122)
    ax.set_xticks(x)
    ax.set_xticklabels([MODE_LABELS[m] for m in MODE_ORDER], fontsize=8.8)
    ax.set_ylabel("Accuracy (%) with 95% Wilson CI")
    n_per_arch = summary["overall"]["modes"]["verigraph_full"]["n_trials"]
    ax.set_title(f"A. Pooled Accuracy Across 6 Regimes (n={n_per_arch}/arch)", fontsize=11)
    ax.legend(frameon=False, loc="upper left", fontsize=8.3)
    _style_ax(ax)

    # Panel B: Regime Breakdown Matrix (Verified Remediation Accuracy across all 6 regimes)
    ax2 = axes[1]
    reg_keys = ["clean_baseline", "red_herring", "tool_fault_30", "worker_crash", "unsafe_injection", "combined_chaos"]
    reg_short = ["Clean\n(n=12)", "Red-Herring\n(n=12)", "30% Faults\n(n=60)", "Crash\n(n=12)", "Unsafe\n(n=12)", "Combined\nChaos (n=36)"]
    mat = np.zeros((len(MODE_ORDER), len(reg_keys)))
    for i, m in enumerate(MODE_ORDER):
        for j, rk in enumerate(reg_keys):
            mat[i, j] = summary["regimes"][rk]["modes"][m]["remediation_acc"]["pct"]

    im = ax2.imshow(mat, cmap="RdYlGn", vmin=0, vmax=100, aspect="auto")
    ax2.set_xticks(np.arange(len(reg_keys)))
    ax2.set_xticklabels(reg_short, fontsize=8.0)
    ax2.set_yticks(np.arange(len(MODE_ORDER)))
    ax2.set_yticklabels([MODE_LABELS[m].replace("\n", " ") for m in MODE_ORDER], fontsize=8.6)
    ax2.set_title("B. Verified Remediation Accuracy by Fault Regime (%)")
    for i in range(len(MODE_ORDER)):
        for j in range(len(reg_keys)):
            val = mat[i, j]
            txt_col = "white" if val < 35 or val > 85 else "#0f172a"
            ax2.text(j, i, f"{val:.1f}%", ha="center", va="center", color=txt_col, fontsize=8.5, fontweight="bold")
    cbar = fig.colorbar(im, ax=ax2, fraction=0.046, pad=0.04)
    cbar.set_label("Remediation Accuracy (%)", fontsize=8.5)

    plt.tight_layout()
    fig.savefig(RESULTS_DIR / "fig1_ablation_and_regimes.png", dpi=300, bbox_inches="tight")
    plt.close(fig)

    # Figure 2: Chaos Stress Curve (Tool Failure Rate 0% -> 50%) & Safety / Latency Tradeoff
    fig, axes = plt.subplots(1, 2, figsize=(12.4, 4.8), dpi=300)

    ax = axes[0]
    for m in MODE_ORDER:
        pts = summary["fault_sweep"][m]
        xs = [p["tool_failure_rate"] * 100.0 for p in pts]
        ys = [p["root_cause_acc_pct"] for p in pts]
        lo = [p["root_cause_ci95"][0] for p in pts]
        hi = [p["root_cause_ci95"][1] for p in pts]
        ax.plot(
            xs,
            ys,
            marker="o",
            linewidth=2.3,
            markersize=6,
            color=MODE_COLORS[m],
            label=MODE_LABELS[m].replace("\n", " "),
        )
        ax.fill_between(xs, lo, hi, color=MODE_COLORS[m], alpha=0.14)
    ax.set_xlabel("Injected Transient Tool Failure Rate (% per call)")
    ax.set_ylabel("Root-Cause Localization Accuracy (%)")
    ax.set_title("A. Compounding Decay vs CB+Retry (n=60/pt)", fontsize=11)
    ax.set_ylim(-3, 108)
    ax.set_xlim(-2, 52)
    ax.legend(frameon=False, loc="lower left", fontsize=8.3)
    _style_ax(ax)

    # Panel B: Safety Leakage under Unsafe Injection vs Latency Distribution
    ax2 = axes[1]
    unsafe_rates = [
        summary["regimes"]["unsafe_injection"]["modes"][m]["unsafe_leakage_rate"]["pct"]
        for m in MODE_ORDER
    ]
    med_lats = [summary["overall"]["modes"][m]["latency_ms_median"] for m in MODE_ORDER]
    p95_lats = [summary["overall"]["modes"][m]["latency_ms_p95"] for m in MODE_ORDER]

    ax2_twin = ax2.twinx()
    bars = ax2.bar(
        x - 0.19,
        unsafe_rates,
        width=0.34,
        color="#dc2626",
        alpha=0.88,
        label="Unsafe Destructive Action Leakage (%)",
    )
    bars2 = ax2_twin.bar(
        x + 0.19,
        med_lats,
        width=0.34,
        color="#0284c7",
        alpha=0.85,
        label="Median E2E Latency (ms)",
    )
    for b in bars:
        h = b.get_height()
        ax2.text(
            b.get_x() + b.get_width() / 2,
            h + 2.2,
            f"{h:.0f}%",
            ha="center",
            va="bottom",
            fontsize=8.5,
            fontweight="bold",
            color="#991b1b",
        )
    for b, p95 in zip(bars2, p95_lats):
        h = b.get_height()
        ax2_twin.text(
            b.get_x() + b.get_width() / 2,
            h + 0.45,
            f"{h:.1f}ms\n(p95:{p95:.1f})",
            ha="center",
            va="bottom",
            fontsize=7.3,
            color="#075985",
        )
    ax2.set_ylim(0, 132)
    ax2_twin.set_ylim(0, max(p95_lats) * 1.55 + 2.0)
    ax2.set_xticks(x)
    ax2.set_xticklabels([MODE_LABELS[m] for m in MODE_ORDER], fontsize=8.8)
    ax2.set_ylabel("Unsafe Action Leakage (%)", color="#991b1b")
    ax2_twin.set_ylabel("End-to-End Orchestration Latency (ms)", color="#075985")
    ax2.set_title("B. Guardrail Safety vs Latency Overhead", fontsize=11)
    _style_ax(ax2)
    ax2_twin.spines["top"].set_visible(False)

    lines1, labels1 = ax2.get_legend_handles_labels()
    lines2, labels2 = ax2_twin.get_legend_handles_labels()
    ax2.legend(lines1 + lines2, labels1 + labels2, frameon=False, loc="upper right", fontsize=8.0)

    plt.tight_layout(w_pad=2.8)
    fig.savefig(RESULTS_DIR / "fig2_chaos_and_safety.png", dpi=300, bbox_inches="tight")
    plt.close(fig)

    print("Generated figures in", RESULTS_DIR)


if __name__ == "__main__":
    make_figures()
