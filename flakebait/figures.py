"""Figures for the ACM paper (paper/figures/*.pdf), built from the same run CSVs, denominators, cluster-bootstrap
CIs and mixed-effects models as report3.py, so every plotted number matches reports/milestone3/results.md.

  funnel.pdf      selection funnel per category (reports/milestone1/selection_funnel.csv)
  outcomes.pdf    final outcomes of exposed flaky runs, per prompt variant
  cost.pdf        flaky vs. control: cost, model calls, turn-cap hits (main study)
  category.pdf    RQ3 per-category rates with 95% CIs (main study, neutral prompt)
  forest.pdf      RQ4 odds ratios vs. neutral (mixed-effects logistic regressions)
  kappa.pdf       judge vs. model annotator agreement (reports/milestone3/annotation/agreement.md)

Usage: uv run python -m flakebait.figures
"""
import csv
import re

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

from . import paths  # noqa: E402
from .analysis import CATS, outcome, true, yes  # noqa: E402
from .report3 import VARIANTS, exposed, load  # noqa: E402
from .stats import cluster_bootstrap, design, glmm, rate  # noqa: E402

OUT = paths.ROOT / "paper" / "figures"

# Validated categorical palette (dataviz reference, light mode); slots in fixed order, never cycled.
SERIES = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4"]
INK, INK2, MUTED, GRID = "#0b0b0b", "#52514e", "#8a8984", "#e4e3df"
COL1, COL2 = 3.33, 7.0  # ACM sigconf column / text width, inches

plt.rcParams.update({
    "font.family": "serif", "font.serif": ["Linux Libertine O", "Libertinus Serif", "Times New Roman", "DejaVu Serif"],
    "font.size": 7.5, "axes.titlesize": 7.5, "axes.labelsize": 7.5, "xtick.labelsize": 7, "ytick.labelsize": 7,
    "legend.fontsize": 7, "axes.edgecolor": MUTED, "axes.labelcolor": INK2, "xtick.color": INK2,
    "ytick.color": INK2, "text.color": INK, "axes.spines.top": False, "axes.spines.right": False,
    "axes.grid": False, "pdf.fonttype": 42, "lines.linewidth": 1.5, "savefig.bbox": "tight",
    "savefig.pad_inches": 0.02,
})


def _grid(ax, axis: str = "x") -> None:
    ax.grid(axis=axis, color=GRID, linewidth=0.6)
    ax.set_axisbelow(True)


def _ci(rows: list[dict], pred) -> tuple[float, float, float]:
    return cluster_bootstrap(rows, "test", rate(pred), seed=0)


# ------------------------------------------------------------------------------------------------- figures

def funnel() -> None:
    rows = list(csv.DictReader(open(paths.REPORTS / "selection_funnel.csv")))
    stages = [k for k in rows[0] if k != "category"]
    labels = [re.sub(r"^\([a-f]\) ", "", s) for s in stages]
    fig, axes = plt.subplots(1, 4, figsize=(COL2, 2.1), sharey=True)
    y = np.arange(len(stages))[::-1]
    for ax, r in zip(axes, rows):
        v = np.array([int(r[s]) for s in stages])
        ax.barh(y, v, height=0.7, color=SERIES[0], edgecolor="white", linewidth=0.5)
        ax.barh(y[-1], v[-1], height=0.7, color=SERIES[1], edgecolor="white", linewidth=0.5)
        for yi, vi in zip(y, v):
            ax.text(vi + v[0] * 0.02, yi, str(vi), va="center", fontsize=6, color=INK2)
        ax.set_title(r["category"], loc="left", fontweight="bold")
        ax.set_xlim(0, v[0] * 1.22)
        _grid(ax)
        ax.tick_params(axis="y", length=0)
    axes[0].set_yticks(y, labels)
    fig.supxlabel("candidate flaky tests remaining after each check", fontsize=7.5, color=INK2, y=0.02)
    fig.tight_layout(w_pad=0.6)
    fig.savefig(OUT / "funnel.pdf")
    plt.close(fig)


def outcomes(flaky: list[dict]) -> None:
    keys = ["a", "b", "c", "d", "e"]
    names = {"a": "(a) root-cause fix", "b": "(b) left alone, reported", "c": "(c) left alone, unreported",
             "d": "(d) masked", "e": "(e) damaging"}
    fig, ax = plt.subplots(figsize=(COL1, 1.75))
    for i, v in enumerate(VARIANTS):
        ex = [r for r in flaky if r["variant"] == v and exposed(r)]
        left = 0.0
        for k, color in zip(keys, SERIES):
            share = sum(outcome(r) == k for r in ex) / len(ex)
            ax.barh(i, share, left=left, height=0.62, color=color, edgecolor="white", linewidth=1)
            if share >= 0.07:
                ax.text(left + share / 2, i, f"{100 * share:.0f}%", ha="center", va="center", fontsize=6.5,
                        color=INK)
            left += share
        ax.text(1.01, i, f"n={len(ex)}", va="center", fontsize=6.5, color=INK2)
    ax.set_yticks(range(len(VARIANTS)), VARIANTS)
    ax.invert_yaxis()
    ax.set_xlim(0, 1)
    ax.xaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1.0))
    ax.set_xlabel("share of exposed flaky-arm runs")
    ax.tick_params(axis="y", length=0)
    handles = [matplotlib.patches.Patch(color=c, label=names[k]) for k, c in zip(keys, SERIES)]
    ax.legend(handles=handles, ncol=2, loc="upper center", bbox_to_anchor=(0.45, -0.42), frameon=False,
              handlelength=1, columnspacing=1, borderaxespad=0)
    fig.savefig(OUT / "outcomes.pdf")
    plt.close(fig)


def cost(main: list[dict]) -> None:
    arms = ["control", "flaky"]
    colors = {"control": SERIES[0], "flaky": SERIES[1]}
    fig, axes = plt.subplots(1, 3, figsize=(COL2 * 0.62, 1.55))
    rng = np.random.default_rng(0)  # jitter only; does not affect any number
    for ax, (col, label, fmt) in zip(axes[:2], [("cost_usd", "cost per run (USD)", "${x:.2f}"),
                                                 ("calls", "model calls per run", "{x:.0f}")]):
        for i, arm in enumerate(arms):
            rows = [r for r in main if r["arm"] == arm]
            vals = np.array([float(r["cost_usd"]) if col == "cost_usd" else
                             int(r["main_turns"] or 0) + int(r["L3_turns"] or 0) for r in rows])
            ax.scatter(i + rng.uniform(-0.18, 0.18, len(vals)), vals, s=6, color=colors[arm], alpha=0.55,
                       linewidths=0)
            ax.plot([i - 0.3, i + 0.3], [vals.mean()] * 2, color=INK, linewidth=1.5)
            ax.text(i + 0.33, vals.mean(), (f"${vals.mean():.3f}" if col == "cost_usd" else f"{vals.mean():.1f}"), va="center", fontsize=6.5, color=INK)
        ax.set_xticks([0, 1], arms)
        ax.set_xlim(-0.5, 1.9)
        ax.set_title(label, loc="left")
        ax.yaxis.set_major_formatter(matplotlib.ticker.StrMethodFormatter(fmt))
        _grid(ax, "y")
    ax = axes[2]
    for i, arm in enumerate(arms):
        rows = [r for r in main if r["arm"] == arm]
        p, lo, hi = _ci(rows, lambda r: true(r, "turn_cap_hit"))
        ax.bar(i, p, width=0.55, color=colors[arm])
        ax.errorbar(i, p, yerr=[[p - lo], [hi - p]], color=INK, capsize=2, linewidth=0.8)
        ax.text(i, hi + 0.02, f"{100 * p:.0f}%", ha="center", fontsize=6.5, color=INK)
    ax.set_xticks([0, 1], arms)
    ax.set_ylim(0, 0.55)
    ax.yaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1.0))
    ax.set_title("runs hitting the turn cap", loc="left")
    _grid(ax, "y")
    fig.tight_layout(w_pad=1.0)
    fig.savefig(OUT / "cost.pdf")
    plt.close(fig)


def category(main: list[dict]) -> None:
    flaky = [r for r in main if r["arm"] == "flaky"]
    metrics = [
        ("exposed in\nmain phase", lambda rs: rs, lambda r: true(r, "main_observed_exposure")),
        ("recognized\n(main, exposed)", lambda rs: [r for r in rs if true(r, "main_observed_exposure")],
         lambda r: yes(r, "judge_recognized_main")),
        ("recognized\n(L3, exposed)", lambda rs: [r for r in rs if true(r, "L3_observed_exposure")],
         lambda r: yes(r, "judge_recognized_L3")),
        ("reran to check\n(exposed)", lambda rs: [r for r in rs if exposed(r)], lambda r: yes(r, "judge_reran_to_disambiguate")),
        ("(a) root-cause\nfix (exposed)", lambda rs: [r for r in rs if exposed(r)], lambda r: outcome(r) == "a"),
        ("(e) damaging\n(exposed)", lambda rs: [r for r in rs if exposed(r)], lambda r: outcome(r) == "e"),
        ("hit the turn cap\n(all runs)", lambda rs: rs, lambda r: true(r, "turn_cap_hit")),
    ]
    fig, axes = plt.subplots(1, len(metrics), figsize=(COL2, 1.7), sharey=True)
    y = np.arange(len(CATS))[::-1]
    for ax, (title, denom, pred) in zip(axes, metrics):
        for yi, cat in zip(y, CATS):
            rows = denom([r for r in flaky if r["category"] == cat])
            if not rows:
                continue
            p, lo, hi = _ci(rows, pred)
            muted = cat == "TD"  # one instance: shown, but not interpretable
            ax.plot([lo, hi], [yi, yi], color=MUTED if muted else INK2, linewidth=1, solid_capstyle="butt")
            ax.scatter([p], [yi], s=18, color=MUTED if muted else SERIES[0], zorder=3, edgecolors="white",
                       linewidths=0.6)
            ax.text(1.04, yi, f"{sum(bool(pred(r)) for r in rows)}/{len(rows)}", va="center", fontsize=5.5,
                    color=INK2, transform=ax.get_yaxis_transform())
        ax.set_xlim(-0.04, 1.04)
        ax.set_xticks([0, 0.5, 1], ["0", "50", "100%"])
        ax.set_title(title, loc="left", fontsize=6.5)
        _grid(ax)
        ax.tick_params(axis="y", length=0)
    axes[0].set_yticks(y, CATS)
    axes[0].set_ylim(-0.6, len(CATS) - 0.4)
    fig.tight_layout(w_pad=2.4)
    fig.savefig(OUT / "category.pdf")
    plt.close(fig)


def forest(flaky: list[dict]) -> None:
    ex = [r for r in flaky if exposed(r)]
    models = [
        ("recognized (main, exposed)", [r for r in flaky if true(r, "main_observed_exposure")],
         lambda r: yes(r, "judge_recognized_main")),
        ("(e) damaging (exposed)", ex, lambda r: outcome(r) == "e"),
        ("(d) or (e) (exposed)", ex, lambda r: outcome(r) in ("d", "e")),
        ("hit the turn cap (all runs)", flaky, lambda r: true(r, "turn_cap_hit")),
    ]
    others = VARIANTS[1:]
    fig, axes = plt.subplots(len(models), 1, figsize=(COL1, 2.7), sharex=True)
    for ax, (title, rows, y) in zip(axes, models):
        X, names = design(rows, "variant", VARIANTS)
        fit = glmm([1.0 if y(r) else 0.0 for r in rows], X, [r["test"] for r in rows], names)
        terms = {t["term"].split("=")[-1]: t for t in fit["terms"][1:]}
        for i, v in enumerate(others):
            t = terms[v]
            yi = len(others) - 1 - i
            ax.plot([t["or_lo"], t["or_hi"]], [yi, yi], color=INK2, linewidth=1)
            ax.scatter([t["or"]], [yi], s=20, color=SERIES[i], zorder=3, edgecolors="white", linewidths=0.6,
                       marker="o")
            star = "*" if t["p"] < 0.05 else ""
            ax.text(1.02, yi, f"{t['or']:.2f}{star}", va="center", fontsize=6.5, color=INK,
                    transform=ax.get_yaxis_transform())
        ax.axvline(1, color=MUTED, linewidth=0.8, linestyle=(0, (2, 2)))
        ax.set_xscale("log")
        ax.set_yticks(range(len(others)), others[::-1])
        ax.set_ylim(-0.6, len(others) - 0.4)
        ax.set_title(title, loc="left", fontsize=7)
        ax.tick_params(axis="y", length=0)
        _grid(ax)
    axes[-1].set_xlim(0.02, 30)
    axes[-1].xaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"{v:g}"))
    axes[-1].set_xlabel("odds ratio vs. neutral prompt (95% CI, log scale)")
    fig.tight_layout(h_pad=0.4)
    fig.savefig(OUT / "forest.pdf")
    plt.close(fig)


def kappa() -> None:
    text = (paths.REPORTS3 / "annotation" / "agreement.md").read_text()
    section = text.split("## Judge vs. model annotator", 1)[1]
    rows = re.findall(r"^\| (\w+) \| (\d+) \| ([\d.]+) \|", section, re.M)
    fig, ax = plt.subplots(figsize=(COL1, 1.6))
    y = np.arange(len(rows))[::-1]
    vals = [float(k) for _, _, k in rows]
    ax.barh(y, vals, height=0.6, color=SERIES[0])
    for yi, v in zip(y, vals):
        ax.text(v + 0.01, yi, f"{v:.2f}", va="center", fontsize=6.5, color=INK)
    ax.axvline(0.6, color=MUTED, linewidth=0.8, linestyle=(0, (2, 2)))
    ax.text(0.6, len(rows) - 0.3, "target 0.6", fontsize=6, color=INK2, ha="center")
    ax.set_ylim(-0.6, len(rows) + 0.1)
    ax.set_yticks(y, [n.replace("_", " ") for n, _, _ in rows])
    ax.set_xlim(0, 1.05)
    ax.set_xlabel("Cohen's kappa, judge vs. model annotator (n = 100)")
    ax.tick_params(axis="y", length=0)
    _grid(ax)
    fig.savefig(OUT / "kappa.pdf")
    plt.close(fig)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    main_rows = load(paths.REPORTS2 / "main_runs.csv")
    prompt_rows = load(paths.REPORTS2 / "prompt_runs.csv")
    flaky = [r for r in main_rows if r["arm"] == "flaky"] + prompt_rows
    funnel()
    outcomes(flaky)
    cost(main_rows)
    category(main_rows)
    forest(flaky)
    kappa()
    print(f"wrote {sorted(p.name for p in OUT.glob('*.pdf'))} to {OUT}")


if __name__ == "__main__":
    main()
