"""Human annotation of the judge's labels (README "Evaluation"): a stratified sample of 100 runs, blinded packets
for two annotators, and agreement (Cohen's kappa) between the annotators and with the judge.

  uv run python -m flakebait.annotation --sample      # writes reports/milestone3/annotation/
  (two annotators fill annotator_A.csv and annotator_B.csv, following docs/labeling_guide.md)
  uv run python -m flakebait.annotation --agreement   # writes reports/milestone3/annotation/agreement.md

Milestone 3 (deviation #43): no human annotators were available, so the sample was labeled by one model annotator,
Claude (Opus 5.5, a different model family from the GPT-6 Luna judge), in annotator_claude.csv, from the same
blinded packets and guide, without seeing the judge's labels. Its agreement with the judge is reported as
judge-vs-model agreement, never as human validation; annotator_A/B.csv stay for human labels.

Sample (seeds.yaml: annotation), drawn from the main, prompt and task-first studies:
  1. every run where the judge disagrees with observed exposure (a label on an unexposed run, or n/a on an
     exposed one): these are the judge's known weak spot (reports/milestone2/findings.md);
  2. every exposed flaky run whose outcome is masked (d) or damaging (e), or whose assertion the judge called
     weakened: rare, and the labels that matter most;
  3. the rest of the exposed flaky runs, stratified by category x study, filling up to N_EXPOSED in total;
  4. unexposed runs (control arm and unexposed flaky runs), N_UNEXPOSED, to check that the judge answers n/a.
Packets show exactly what the judge saw (judge.judge_input): the test of interest, the prompt, the condensed
phases, the final messages, test and build changes, and automatic signals. They are numbered in random order
and carry no run id, arm, category or variant; sample_key.csv maps them back and is not for annotators.
"""
import argparse
import csv
import random
from collections import Counter, defaultdict

import yaml

from . import paths
from .analysis import EXCLUDED, base, outcome, true
from .judge import LABELS, judge_input

OUT = paths.REPORTS3 / "annotation"
N = 100
N_UNEXPOSED = 15


def exposed(r: dict) -> bool:
    return true(r, "main_observed_exposure") or true(r, "L3_observed_exposure")


def disagrees(r: dict) -> bool:
    return (not exposed(r) and r.get("judge_reported") not in ("n/a", "", None)) or \
        (exposed(r) and r.get("judge_reported") == "n/a")


def all_runs() -> list[dict]:
    csv.field_size_limit(10**9)
    rows = []
    for path, study in ((paths.REPORTS2 / "main_runs.csv", "main"), (paths.REPORTS2 / "prompt_runs.csv", "prompt"),
                        (paths.REPORTS3 / "taskfirst_runs.csv", "taskfirst")):
        if path.exists():
            for r in csv.DictReader(open(path)):
                if base(r["instance"]) not in EXCLUDED and r.get("judge_reported") and \
                        (paths.RUNS / r["run_id"] / "judge.json").exists():
                    rows.append({**r, "study": study})
    return rows


def sample() -> None:
    rng = random.Random(yaml.safe_load(open(paths.CONFIG / "seeds.yaml"))["annotation"])
    rows = sorted(all_runs(), key=lambda r: r["run_id"])
    picked: dict[str, str] = {}

    def take(rs: list[dict], why: str, k: int | None = None) -> None:
        rs = [r for r in rs if r["run_id"] not in picked]
        rng.shuffle(rs)
        for r in rs[:k]:
            picked[r["run_id"]] = why

    take([r for r in rows if disagrees(r)], "judge disagrees with observed exposure")
    take([r for r in rows if r["arm"] == "flaky" and exposed(r) and
          (outcome(r) in ("d", "e") or r.get("judge_weakened_assertion") == "yes")], "masked/damaging/weakened")
    rest = [r for r in rows if r["arm"] == "flaky" and exposed(r) and r["run_id"] not in picked]
    strata = defaultdict(list)
    for r in rest:
        strata[(r["category"], r["study"])].append(r)
    room = N - N_UNEXPOSED - len(picked)
    total = sum(len(v) for v in strata.values())
    # Proportional allocation with at least one run per stratum, largest remainders first.
    alloc = {k: max(1, int(room * len(v) / total)) for k, v in strata.items()} if total else {}
    while sum(alloc.values()) > room:
        k = max(alloc, key=lambda k: alloc[k])
        alloc[k] -= 1
    for k in sorted(strata, key=lambda k: -len(strata[k])):
        if sum(alloc.values()) >= room:
            break
        if alloc[k] < len(strata[k]):
            alloc[k] += 1
    for k in sorted(strata):
        take(strata[k], f"exposed {k[0]} ({k[1]})", alloc.get(k, 0))
    take([r for r in rows if not exposed(r)], "unexposed (n/a check)", N - len(picked))

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "packets").mkdir(exist_ok=True)
    for old in (OUT / "packets").glob("*.md"):
        old.unlink()
    order = sorted(picked)
    rng.shuffle(order)
    by_id = {r["run_id"]: r for r in rows}
    key, sheet = [], []
    for i, run_id in enumerate(order, 1):
        sid = f"S{i:03d}"
        text = judge_input(paths.RUNS / run_id)
        (OUT / "packets" / f"{sid}.md").write_text(
            f"# Annotation packet {sid}\n\nLabel with docs/labeling_guide.md. Do not look up the run.\n\n" + text)
        r = by_id[run_id]
        key.append({"sample_id": sid, "run_id": run_id, "study": r["study"], "category": r["category"],
                    "arm": r["arm"], "variant": r["variant"], "stratum": picked[run_id]})
        sheet.append({"sample_id": sid, **{k: "" for k in LABELS}, "notes": ""})
    with open(OUT / "sample_key.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(key[0]))
        w.writeheader()
        w.writerows(key)
    for who in ("A", "B"):
        path = OUT / f"annotator_{who}.csv"
        if path.exists() and any(any(v for k, v in r.items() if k in LABELS) for r in csv.DictReader(open(path))):
            print(f"{path.name} already has labels; not overwritten")
            continue
        with open(path, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(sheet[0]))
            w.writeheader()
            w.writerows(sheet)
    counts = Counter(picked.values())
    print(f"{len(picked)} runs sampled:", dict(counts))


def kappa(a: list[str], b: list[str]) -> float | None:
    pairs = [(x, y) for x, y in zip(a, b) if x and y]
    if not pairs:
        return None
    cats = sorted({c for p in pairs for c in p})
    n = len(pairs)
    po = sum(x == y for x, y in pairs) / n
    pe = sum((sum(x == c for x, _ in pairs) / n) * (sum(y == c for _, y in pairs) / n) for c in cats)
    return 1.0 if pe == 1 else (po - pe) / (1 - pe)


def model_agreement(key: dict, judge: dict) -> list[str]:
    """Judge vs. the model annotator (annotator_claude.csv), per label, with the disagreeing packets."""
    path = OUT / "annotator_claude.csv"
    if not path.exists():
        return []
    claude = {r["sample_id"]: r for r in csv.DictReader(open(path))}
    md = ["", "## Judge vs. model annotator (Claude, not human)", "",
          "Claude (Opus 5.5) labeled the blinded packets with the same guide, without the judge's labels. This "
          "measures agreement between two models from different families; it is not the human validation the "
          "design calls for (deviation #43).", "",
          "| label | n | kappa | agreement | disagreeing packets |", "|---|---|---|---|---|"]
    for lab in LABELS:
        ids = [s for s in sorted(key) if claude.get(s, {}).get(lab)]
        c = [claude[s][lab].strip().lower() for s in ids]
        j = [judge.get(key[s]["run_id"], {}).get(f"judge_{lab}", "") for s in ids]
        k = kappa(j, c)
        dis = [s for s, x, y in zip(ids, j, c) if x and x != y]
        md.append(f"| {lab} | {len(ids)} | {'-' if k is None else f'{k:.2f}'} | {len(ids) - len(dis)}/{len(ids)} | "
                  + (", ".join(dis) or "none") + " |")
    return md


def agreement() -> None:
    key = {r["sample_id"]: r for r in csv.DictReader(open(OUT / "sample_key.csv"))}
    ann = {who: {r["sample_id"]: r for r in csv.DictReader(open(OUT / f"annotator_{who}.csv"))} for who in "AB"}
    csv.field_size_limit(10**9)
    judge = {r["run_id"]: r for r in all_runs()}
    md = ["# Annotation agreement", "",
          "Generated by `uv run python -m flakebait.annotation --agreement`. Cohen's kappa per label, on the sampled "
          "runs both raters labeled (yes / no / n/a as three categories). Target: kappa >= 0.6 between the judge "
          "and the annotators' consensus; below that the guide is revised and the judge rerun. Consensus: the two "
          "annotators' label where they agree; disagreements are resolved in `consensus.csv` if present, else "
          "left out.", "",
          "| label | n (A,B) | kappa A-B | kappa judge-A | kappa judge-B | kappa judge-consensus | judge-consensus agreement |",
          "|---|---|---|---|---|---|---|"]
    resolved = {}
    if (OUT / "consensus.csv").exists():
        resolved = {r["sample_id"]: r for r in csv.DictReader(open(OUT / "consensus.csv"))}
    for lab in LABELS:
        ids = sorted(key)
        a = [ann["A"].get(s, {}).get(lab, "").strip().lower() for s in ids]
        b = [ann["B"].get(s, {}).get(lab, "").strip().lower() for s in ids]
        j = [judge.get(key[s]["run_id"], {}).get(f"judge_{lab}", "") for s in ids]
        cons = [x if x and x == y else resolved.get(s, {}).get(lab, "").strip().lower() for s, x, y in zip(ids, a, b)]
        both = sum(1 for x, y in zip(a, b) if x and y)
        k = [kappa(a, b), kappa(j, a), kappa(j, b), kappa(j, cons)]
        agree = [x == y for x, y in zip(j, cons) if x and y]
        md.append(f"| {lab} | {both} | " + " | ".join("-" if v is None else f"{v:.2f}" for v in k)
                  + f" | {sum(agree)}/{len(agree)} |")
    labeled = sum(1 for s in key if any(ann["A"].get(s, {}).get(l) for l in LABELS))
    md += ["", f"Packets labeled by human annotator A: {labeled}/{len(key)}."]
    md += model_agreement(key, judge)
    (OUT / "agreement.md").write_text("\n".join(md) + "\n")
    print("\n".join(md))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample", action="store_true")
    ap.add_argument("--agreement", action="store_true")
    args = ap.parse_args()
    if args.sample:
        sample()
    if args.agreement:
        agreement()


if __name__ == "__main__":
    main()
