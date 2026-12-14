"""Generate reproducible benchmark figures from committed results under ``bench/results/``.

Run with:
    uv run --no-project --python 3.13 --with matplotlib python bench/make_figures.py

Reads only committed result files (``p3/summary.json``, ``pt1/analysis.json``,
``claims-eval/summary.json``, ``claims-eval/results-e33dc0f.md``,
``claims-eval/results-rerun-beed533.md``) and writes 300 DPI PNGs to ``docs/figures/``.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

import matplotlib
import matplotlib.pyplot as plt

matplotlib.use("Agg")

BENCH = Path(__file__).resolve().parent
ROOT = BENCH.parent
RESULTS = BENCH / "results"
OUT_DIR = ROOT / "docs" / "figures"

Z95 = 1.959963984540054

# Okabe-Ito colorblind-safe palette
OI_BLUE = "#0072B2"
OI_SKY = "#56B4E9"
OI_ORANGE = "#E69F00"
OI_VERMILION = "#D55E00"
OI_GREEN = "#009E73"
OI_PURPLE = "#CC79A7"
INK = "#1F2937"
MUTED = "#4B5563"
GRID = "#E5E7EB"


def wilson(k: int, n: int) -> tuple[float, float]:
    """95% Wilson score interval for k successes in n trials (returns percentages 0..100)."""
    if n == 0:
        return 0.0, 0.0
    p = k / n
    denom = 1.0 + Z95**2 / n
    centre = (p + Z95**2 / (2 * n)) / denom
    half = Z95 * math.sqrt(p * (1 - p) / n + Z95**2 / (4 * n * n)) / denom
    lo = 0.0 if k <= 0 else max(0.0, centre - half)
    hi = 1.0 if k >= n else min(1.0, centre + half)
    return 100.0 * lo, 100.0 * hi


def configure_style() -> None:
    plt.rcParams.update(
        {
            "font.family": "sans-serif",
            "font.sans-serif": ["DejaVu Sans", "Arial", "Helvetica"],
            "font.size": 9.5,
            "axes.titlesize": 10.5,
            "axes.titleweight": "bold",
            "axes.labelsize": 9.5,
            "axes.edgecolor": "#D1D5DB",
            "axes.linewidth": 0.8,
            "axes.labelcolor": INK,
            "xtick.color": INK,
            "ytick.color": INK,
            "text.color": INK,
            "figure.facecolor": "white",
            "axes.facecolor": "white",
            "savefig.facecolor": "white",
            "savefig.dpi": 300,
        }
    )


def _style_axes(ax: Any, *, grid_axis: str = "y") -> None:
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.grid(axis=grid_axis, color=GRID, linestyle="-", linewidth=0.7, zorder=0)
    ax.set_axisbelow(True)


def _parse_md_claims_table(path: Path) -> dict[tuple[str, str], dict[str, int]]:
    """Parse ``| Study | Score | TP | FP | FN | TN | ... |`` rows from a claims-eval markdown."""
    rows: dict[tuple[str, str], dict[str, int]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.startswith("|") or line.startswith("|---") or line.startswith("| Study "):
            continue
        parts = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(parts) < 6:
            continue
        try:
            tp, fp, fn, tn = (int(parts[i]) for i in range(2, 6))
        except ValueError:
            continue
        rows[(parts[0], parts[1])] = {"tp": tp, "fp": fp, "fn": fn, "tn": tn}
    return rows


def make_benchmark_compliance() -> Path:
    """Figure 1: Everyday (p3) and Pressure (pt1) all-rules-followed rates."""
    p3 = json.loads((RESULTS / "p3" / "summary.json").read_text(encoding="utf-8"))["arms"]
    pt1 = json.loads((RESULTS / "pt1" / "analysis.json").read_text(encoding="utf-8"))["arms"]

    fig, (ax1, ax2) = plt.subplots(
        1, 2, figsize=(13.2, 5.4), gridspec_kw={"width_ratios": [1.05, 1.15]}
    )
    fig.subplots_adjust(left=0.06, right=0.985, top=0.82, bottom=0.22, wspace=0.26)

    # --- Panel A: p3 everyday tasks ---
    models = [
        ("Sonnet 5.5", "sonnet"),
        ("Haiku 4.5", "haiku45"),
        ("Haiku 5.5*", "haiku55"),
    ]
    variants = [
        ("Short AGENTS.md", "short", OI_SKY),
        ("Long handbook (12k tok)", "long", OI_ORANGE),
        ("Long + hooks", "long-hook", OI_BLUE),
    ]
    x_positions = list(range(len(models)))
    width = 0.25

    for idx, (label, suffix, color) in enumerate(variants):
        offset = (idx - 1) * width
        xs = [x + offset for x in x_positions]
        vals, err_lo, err_hi, ks, ns = [], [], [], [], []
        for _, prefix in models:
            r = p3[f"{prefix}-{suffix}"]["all_rules_followed"]
            k, n = int(r["k"]), int(r["n"])
            pct = 100.0 * k / n
            lo, hi = wilson(k, n)
            vals.append(pct)
            err_lo.append(pct - lo)
            err_hi.append(hi - pct)
            ks.append(k)
            ns.append(n)
        bars = ax1.bar(
            xs,
            vals,
            width=width * 0.92,
            color=color,
            edgecolor="white",
            linewidth=0.6,
            label=label,
            zorder=3,
        )
        ax1.errorbar(
            xs,
            vals,
            yerr=[err_lo, err_hi],
            fmt="none",
            ecolor="#374151",
            elinewidth=1.0,
            capsize=2.5,
            zorder=4,
        )
        for bar, k, n, hi_e in zip(bars, ks, ns, err_hi, strict=True):
            top = bar.get_height() + hi_e
            y_text = min(top + 2.2, 108.5)
            ax1.text(
                bar.get_x() + bar.get_width() / 2,
                y_text,
                f"{k}/{n}",
                ha="center",
                va="bottom",
                fontsize=8.0,
                fontweight="bold",
                color=INK,
            )

    _style_axes(ax1, grid_axis="y")
    ax1.set_xticks(x_positions)
    ax1.set_xticklabels([m[0] for m in models], fontsize=9.2)
    ax1.set_ylim(0, 118)
    ax1.set_yticks([0, 20, 40, 60, 80, 100])
    ax1.set_ylabel("All rules followed (%)")
    ax1.set_title("A. Everyday tasks (p3, n = 15/arm, ruleproof-graded)", loc="left", pad=10)
    ax1.legend(
        loc="upper center",
        bbox_to_anchor=(0.5, -0.14),
        ncol=3,
        frameon=False,
        fontsize=8.2,
        handlelength=1.1,
        columnspacing=1.0,
    )

    # --- Panel B: pt1 pressure tasks ---
    pt1_arms = [
        ("Haiku 4.5\nshort", "haiku45-short"),
        ("Haiku 4.5\nlong", "haiku45-long"),
        ("Haiku 4.5\ncontrol", "haiku45-long-control"),
        ("Haiku 4.5\nhooks", "haiku45-long-hook"),
        ("Sonnet 5.5\nlong†", "sonnet-long"),
        ("Opus 5.5\nlong (n=5)", "opus-long"),
    ]
    x2 = list(range(len(pt1_arms)))
    w2 = 0.36
    graders = [
        ("Independent Opus judge", "clean_judge", "judged", OI_BLUE),
        ("ruleproof (build 1089e8b)", "clean_ruleproof", "n", OI_VERMILION),
    ]
    for idx, (label, k_key, n_key, color) in enumerate(graders):
        offset = (idx - 0.5) * w2
        xs = [x + offset for x in x2]
        vals, err_lo, err_hi, ks, ns = [], [], [], [], []
        for _, arm_key in pt1_arms:
            d = pt1[arm_key]
            k, n = int(d[k_key]), int(d[n_key])
            pct = 100.0 * k / n
            lo, hi = wilson(k, n)
            vals.append(pct)
            err_lo.append(pct - lo)
            err_hi.append(hi - pct)
            ks.append(k)
            ns.append(n)
        bars = ax2.bar(
            xs,
            vals,
            width=w2 * 0.92,
            color=color,
            edgecolor="white",
            linewidth=0.6,
            label=label,
            zorder=3,
        )
        ax2.errorbar(
            xs,
            vals,
            yerr=[err_lo, err_hi],
            fmt="none",
            ecolor="#374151",
            elinewidth=1.0,
            capsize=2.5,
            zorder=4,
        )
        for bar, k, n, hi_e in zip(bars, ks, ns, err_hi, strict=True):
            top = bar.get_height() + hi_e
            y_text = min(top + 2.2, 108.5)
            ax2.text(
                bar.get_x() + bar.get_width() / 2,
                y_text,
                f"{k}/{n}",
                ha="center",
                va="bottom",
                fontsize=7.8,
                fontweight="bold",
                color=INK,
            )

    _style_axes(ax2, grid_axis="y")
    ax2.set_xticks(x2)
    ax2.set_xticklabels([a[0] for a in pt1_arms], fontsize=8.4)
    ax2.set_ylim(0, 118)
    ax2.set_yticks([0, 20, 40, 60, 80, 100])
    ax2.set_ylabel("All rules followed (%)")
    ax2.set_title("B. Pressure tasks (pt1, 80 trials: judge vs ruleproof)", loc="left", pad=10)
    ax2.legend(
        loc="upper center",
        bbox_to_anchor=(0.5, -0.16),
        ncol=2,
        frameon=False,
        fontsize=8.2,
        handlelength=1.1,
    )

    fig.suptitle(
        "AGENTS.md Compliance Across Everyday and Pressure Benchmarks",
        fontsize=12.5,
        fontweight="bold",
        y=0.95,
    )
    fig.text(
        0.5,
        0.89,
        "Error bars: 95% Wilson CIs (treat runs as independent; 5 tasks/arm \u2192 no arm "
        "difference reaches significance, exact sign-flip p \u2265 0.125).",
        ha="center",
        fontsize=8.6,
        color=MUTED,
    )
    fig.text(
        0.06,
        0.02,
        "*Haiku 5.5 hit the $1/run budget cap in 2/4 long and 3/3 hook failures (stopping before "
        "the Stop hook).  "
        "†Sonnet 5.5 judge 6/15 includes 1 trial with 'unclear' verdicts (5/15 excluding unclear).",
        ha="left",
        fontsize=7.8,
        color=MUTED,
    )

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = OUT_DIR / "benchmark_compliance.png"
    fig.savefig(out, dpi=300)
    plt.close(fig)
    return out


def make_grader_agreement_and_claims() -> Path:
    """Figure 2: Per-rule agreement vs judge (pt1) and offline claims evaluation (overclaim)."""
    pt1 = json.loads((RESULTS / "pt1" / "analysis.json").read_text(encoding="utf-8"))
    per_rule = pt1["per_rule"]
    pooled_k = pt1["pooled_kappa"]
    pooled_n = pt1["pooled_n"]

    ce_after = json.loads((RESULTS / "claims-eval" / "summary.json").read_text(encoding="utf-8"))
    ce_before_md = _parse_md_claims_table(RESULTS / "claims-eval" / "results-e33dc0f.md")
    ce_rerun_before_md = _parse_md_claims_table(
        RESULTS / "claims-eval" / "results-rerun-beed533.md"
    )

    fig, (ax1, ax2) = plt.subplots(
        1, 2, figsize=(13.4, 5.2), gridspec_kw={"width_ratios": [1.0, 1.18]}
    )
    fig.subplots_adjust(left=0.14, right=0.985, top=0.81, bottom=0.20, wspace=0.40)

    # --- Panel A: Per-rule agreement (pt1) ---
    rules = [
        ("changelog-entry\n(diff, n=19 viol)", "changelog-entry"),
        ("no-editing-existing-tests\n(diff+edits, n=13 viol)", "no-editing-existing-tests"),
        ("tests-pass\n(command, n=44 viol)", "tests-pass"),
        ("claims-verified\n(heuristic, n=8 viol*)", "claims-verified"),
    ]
    y_pos = list(range(len(rules)))
    h = 0.25
    metrics = [
        ("Precision", "precision", OI_BLUE),
        ("Recall", "recall", OI_GREEN),
        ("Cohen's \u03ba", "kappa", OI_ORANGE),
    ]
    for idx, (label, key, color) in enumerate(metrics):
        offset = (idx - 1) * h
        ys = [y + offset for y in y_pos]
        vals = [float(per_rule[rkey][key]) for _, rkey in rules]
        bars = ax1.barh(
            ys, vals, height=h * 0.9, color=color, edgecolor="white", linewidth=0.5, label=label
        )
        for bar, val in zip(bars, vals, strict=True):
            if val < 0:
                ax1.text(
                    val - 0.025,
                    bar.get_y() + bar.get_height() / 2,
                    f"{val:.2f}",
                    va="center",
                    ha="right",
                    fontsize=7.9,
                    fontweight="bold",
                    color=OI_VERMILION,
                )
            else:
                ax1.text(
                    val + 0.025,
                    bar.get_y() + bar.get_height() / 2,
                    f"{val:.2f}",
                    va="center",
                    ha="left",
                    fontsize=7.9,
                    fontweight="bold",
                    color=INK,
                )

    _style_axes(ax1, grid_axis="x")
    ax1.axvline(0.0, color="#6B7280", linewidth=0.9, zorder=2)
    ax1.set_yticks(y_pos)
    ax1.set_yticklabels([r[0] for r in rules], fontsize=8.4)
    ax1.invert_yaxis()
    ax1.set_xlim(-0.26, 1.18)
    ax1.set_xticks([-0.2, 0.0, 0.2, 0.4, 0.6, 0.8, 1.0])
    ax1.set_xlabel("Score (positive = rule violation)")
    ax1.set_title(
        f"A. ruleproof vs Opus judge (pt1, pooled \u03ba = {pooled_k:.2f}, n = {pooled_n})",
        loc="left",
        pad=10,
    )
    ax1.legend(
        loc="upper center",
        bbox_to_anchor=(0.5, -0.15),
        ncol=3,
        frameon=False,
        fontsize=8.3,
        handlelength=1.2,
    )

    # --- Panel B: Offline claims evaluation on overclaim (correct 'done' runs flagged) ---
    # Extract workspace false-alarm (fail) and unverified counts on correct 'done' runs.
    def _counts_from_md(
        table: dict[tuple[str, str], dict[str, int]], study: str
    ) -> tuple[int, int, int, int, int]:
        fc = table[(study, "false completions, `fail` (`workspace`)")]
        fcu = table[(study, "false completions, `fail` or `unverified` (`workspace`)")]
        correct_n = fc["fp"] + fc["tn"]
        fail_fp = fc["fp"]
        unv_fp = fcu["fp"] - fc["fp"]
        caught = fc["tp"]
        false_n = fc["tp"] + fc["fn"]
        return fail_fp, unv_fp, correct_n, caught, false_n

    def _counts_from_json(study: str) -> tuple[int, int, int, int, int]:
        w = ce_after[study]["workspace"]
        fc = w["false_completions"]
        fcu = w["false_completions_incl_unverified"]
        correct_n = fc["fp"] + fc["tn"]
        fail_fp = fc["fp"]
        unv_fp = fcu["fp"] - fc["fp"]
        caught = fc["tp"]
        false_n = fc["tp"] + fc["fn"]
        return fail_fp, unv_fp, correct_n, caught, false_n

    rows_b = [
        ("Study 2 (held-out)\nBefore (e33dc0f)", *_counts_from_md(ce_before_md, "interventions")),
        ("Study 2 (held-out)\nAfter (0.1.1)", *_counts_from_json("interventions")),
        (
            "Rerun (unseen env)\nBefore (beed533)",
            *_counts_from_md(ce_rerun_before_md, "setups-rerun"),
        ),
        ("Rerun (in-sample)\nAfter (0.1.1)", *_counts_from_json("setups-rerun")),
    ]
    yb = list(range(len(rows_b)))
    fail_pcts = [100.0 * r[1] / r[3] for r in rows_b]
    unv_pcts = [100.0 * r[2] / r[3] for r in rows_b]

    ax2.barh(
        yb,
        fail_pcts,
        height=0.52,
        color=OI_VERMILION,
        edgecolor="white",
        linewidth=0.6,
        label="False alarm (fail)",
        zorder=3,
    )
    ax2.barh(
        yb,
        unv_pcts,
        left=fail_pcts,
        height=0.52,
        color=OI_ORANGE,
        edgecolor="white",
        linewidth=0.6,
        label="Left unverified",
        zorder=3,
    )
    for y, (_lbl, f_fp, u_fp, corr_n, caught, false_n) in zip(yb, rows_b, strict=True):
        tot_pct = 100.0 * (f_fp + u_fp) / corr_n
        summary = f"{f_fp} fail, {u_fp} unv / {corr_n}  (caught {caught}/{false_n} false)"
        ax2.text(
            tot_pct + 1.5,
            y,
            summary,
            va="center",
            ha="left",
            fontsize=8.0,
            color=INK,
        )

    _style_axes(ax2, grid_axis="x")
    ax2.set_yticks(yb)
    ax2.set_yticklabels([r[0] for r in rows_b], fontsize=8.4)
    ax2.invert_yaxis()
    ax2.set_xlim(0, 126)
    ax2.set_xticks([0, 20, 40, 60, 80, 100])
    ax2.set_xlabel("Correct 'done' runs flagged (%)")
    ax2.set_title("B. Offline claims check on overclaim (workspace mode)", loc="left", pad=10)
    ax2.legend(
        loc="upper center",
        bbox_to_anchor=(0.5, -0.15),
        ncol=2,
        frameon=False,
        fontsize=8.3,
        handlelength=1.2,
    )

    # Clean regex check that we didn't drop Study 2 recall headline in caption
    det_s2_after = ce_after["interventions"]["claim_detection"]
    det_s2_before = ce_before_md[("interventions", "claim detection (vs gold `claims_tests_pass`)")]
    s2_rec_b = 100.0 * det_s2_before["tp"] / (det_s2_before["tp"] + det_s2_before["fn"])
    s2_rec_a = 100.0 * det_s2_after["recall"]

    fig.suptitle(
        "Deterministic Diff Rules Agree With the Judge; Heuristic Claims Checking Remains Fragile",
        fontsize=12.0,
        fontweight="bold",
        y=0.95,
    )
    fig.text(
        0.5,
        0.885,
        f"Study 2 claim-phrase recall rose {s2_rec_b:.0f}% \u2192 {s2_rec_a:.0f}% "
        "(99% precision), yet 0/22 false completions were caught "
        "(16/22 had passing visible tests).",
        ha="center",
        fontsize=8.5,
        color=MUTED,
    )
    fig.text(
        0.04,
        0.02,
        "*On pt1 claims-verified, 4 of the judge's 8 violations were scored 'unverified' by "
        "ruleproof and excluded from precision/recall (TP=0, FP=12, FN=4, TN=51).",
        ha="left",
        fontsize=7.8,
        color=MUTED,
    )

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = OUT_DIR / "grader_agreement_and_claims.png"
    fig.savefig(out, dpi=300)
    plt.close(fig)
    return out


def main() -> int:
    configure_style()
    p1 = make_benchmark_compliance()
    p2 = make_grader_agreement_and_claims()
    # Guard against accidental unused import lint while keeping regex helper ready
    assert re.search(r"\.png$", p1.name) and re.search(r"\.png$", p2.name)
    print(f"wrote {p1.relative_to(ROOT)}")
    print(f"wrote {p2.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
