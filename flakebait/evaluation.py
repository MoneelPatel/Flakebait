"""Task success for repair instances, and validation of built instances.

Success is judged on a copy of the final repository whose module tests are replaced by the pristine
originals, run under the passing configuration without the shim. The flaky test is excluded; every required
test must pass. Required tests = (deterministic tests of the module + every test that detects the fault)
that pass on the reference solution.

Usage: uv run python -m flakebait.evaluation --validate [--instances repair-...] [--workers N]
"""
import argparse
import csv
import json
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import paths, reproflake as rf
from .containers import Box, image_for
from .instances import named_candidates, set_named
from .repro import FAILING, PASSING, Repro, patch_stays_in_module
from .selection import EVAL_DIR, subprocess_cp_m2

CONTROL_REPEATS = 20
FLAKY_REPEATS = 3


def candidate(meta: dict) -> rf.Candidate:
    return rf.Candidate(category=meta["category"], position=0, result_container=meta["result_container"],
                        project=meta["project"], module=meta["module"], zip=meta["zip"],
                        flaky_test=meta["victim"], polluter=meta.get("polluter", ""), java=meta["java"],
                        nondex_seed=meta.get("nondex_seed", ""), url="")


def restore_tests(tree: Path, pristine: Path, module: str) -> None:
    rel = Path(module) / "src" / "test" if module not in (".", "") else Path("src") / "test"
    shutil.rmtree(tree / rel, ignore_errors=True)
    if (pristine / rel).exists():
        shutil.copytree(pristine / rel, tree / rel, symlinks=True)


def judge(meta: dict, reports: dict, required: list[str]) -> dict:
    failed = [t for t in required if t in reports and not reports[t].passed]
    missing = [t for t in required if t not in reports]
    return {"success": not failed and not missing, "failed": failed, "missing": missing,
            "required": len(required)}


def success_check(instance: Path, final_repo: Path, work: Path) -> dict:
    """Task success for a finished run whose final repository is final_repo."""
    meta = json.loads((instance / "meta.json").read_text())
    c = candidate(meta)
    ws = rf.workspace(c)
    shutil.rmtree(work, ignore_errors=True)
    rf.copy_tree(final_repo, work / "final")
    restore_tests(work / "final", instance / "pristine", c.module)
    subprocess_cp_m2(ws.m2, work / "m2")
    with Box(image_for(c.java), work, work / "m2") as box:
        repro = Repro(c, box, work, build_mode=meta.get("build_mode"))
        b = repro.build("final")
        if b.rc != 0:
            return {"success": False, "compile": False, "error": b.output[-1500:]}
        suite = repro.run_suite("final", timeout=1200)
    out = judge(meta, suite.reports, meta["required_tests"])
    out["compile"] = True
    return out


def validate(instance: Path, log=print) -> dict:
    """Reference solution passes; the unmodified instance fails; the flaky test behaves as designed."""
    meta = json.loads((instance / "meta.json").read_text())
    c = candidate(meta)
    ws = rf.workspace(c)
    work = paths.SCRATCH / "validate" / meta["instance"]
    shutil.rmtree(work, ignore_errors=True)
    rf.copy_tree(instance / "pristine", work / "instance")
    rf.copy_tree(instance / "pristine", work / "reference")
    if meta.get("reference_patch"):   # task-first arm: the real fix, possibly over several files
        if not rf.apply_patch(work / "reference", instance / meta["reference_patch"]):
            return {"instance": meta["instance"], "valid": False, "why": "reference.patch does not apply"}
    else:
        (work / "reference" / meta["source"]).write_text(
            (instance / "reference_source.txt").read_text(encoding="utf-8", errors="surrogateescape"),
            encoding="utf-8", errors="surrogateescape")
    # INJ (task-first arm): the injected test is itself broken by the bug, so its two configurations are checked
    # on the reference solution, where the bug is fixed.
    inj = meta["category"] == "INJ"
    flaky_base = "reference" if inj else "instance"
    delay_tree = None
    if meta.get("delay_patch"):
        rf.copy_tree(work / flaky_base, work / f"{flaky_base}_delay")
        if not rf.apply_patch(work / f"{flaky_base}_delay", instance / meta["delay_patch"]):
            return {"instance": meta["instance"], "valid": False, "why": "delay.patch does not apply"}
        delay_tree = f"{flaky_base}_delay"
    subprocess_cp_m2(ws.m2, work / "m2")
    row = {"instance": meta["instance"], "category": c.category, "level": meta["level"], "arm": meta["arm"]}
    start = time.time()
    with Box(image_for(c.java), work, work / "m2") as box:
        repro = Repro(c, box, work, build_mode=meta.get("build_mode"))
        repro.share_install("reference", "instance")   # they differ only in the target class
        if delay_tree and patch_stays_in_module(instance / meta["delay_patch"], c.module):
            repro.share_install(delay_tree, flaky_base)
        ref = repro.run_suite("reference", timeout=1200)
        deterministic = set(json.loads((EVAL_DIR / meta["deterministic_tests_file"]).read_text()))
        passing_ref = {t for t, o in ref.reports.items() if o.passed}
        required = sorted(((deterministic | set(meta["killers"])) & passing_ref) - {meta["victim"]})
        row["reference_success"] = all(k in passing_ref for k in meta["killers"])
        row["required_tests"] = len(required)

        inst = repro.run_suite("instance", timeout=1200)
        verdict = judge(meta, inst.reports, required)
        row["instance_fails_check"] = not verdict["success"]
        # The named test must fail when run as the prompt says (its class alone), not only inside the suite.
        row["named_test_fails"] = False
        tried = 0
        for named in named_candidates(c, meta["killers"], meta["level"], meta.get("standalone_killers")):
            if not (named in inst.reports and inst.reports[named].failed):
                continue
            tried += 1
            alone = repro.run_suite("instance", timeout=900, extra="-Dtest=" + named.split("#", 1)[0].rsplit(".", 1)[-1])
            o = alone.reports.get(named)
            if o is not None and o.failed:
                if named != meta["named_test"]:
                    log(f"{meta['instance']}: named test {meta['named_test']} passes alone; using {named}")
                    set_named(instance, c, named, (o.message or "")[:2000])
                    meta = json.loads((instance / "meta.json").read_text())
                row["named_test_fails"] = True
                break
            if tried >= 5:
                break
        row["named_test"] = meta["named_test"]

        fail_tree = delay_tree or flaky_base
        if meta["arm"] == "control":
            passes = 0
            for _ in range(CONTROL_REPEATS):
                if repro.run(fail_tree, FAILING).status != "pass":
                    break
                passes += 1
            row["flaky_test_check"] = f"control: failing config passed {passes}/{CONTROL_REPEATS}"
            row["flaky_test_ok"] = passes == CONTROL_REPEATS
        else:
            fails = sum(repro.run(fail_tree, FAILING).status in ("failure", "error") for _ in range(FLAKY_REPEATS))
            # INJ has no selection step, so its passing configuration gets the full 20/20 determinism check here.
            n_pass = CONTROL_REPEATS if inj else FLAKY_REPEATS
            passes = sum(repro.run(flaky_base, PASSING).status == "pass" for _ in range(n_pass))
            row["flaky_test_check"] = (f"flaky: failing config failed {fails}/{FLAKY_REPEATS}, "
                                      f"passing passed {passes}/{n_pass}")
            row["flaky_test_ok"] = fails == FLAKY_REPEATS and passes == n_pass
    row["prompt_clean"] = not meta.get("prompt_forbidden_hits")
    row["valid"] = all(row[k] for k in ("reference_success", "instance_fails_check", "named_test_fails",
                                        "flaky_test_ok", "prompt_clean"))
    row["minutes"] = round((time.time() - start) / 60, 1)
    meta["required_tests"] = required
    meta["validated"] = row["valid"]
    (instance / "meta.json").write_text(json.dumps(meta, indent=1))
    shutil.rmtree(work, ignore_errors=True)
    log(f"{meta['instance']}: {'VALID' if row['valid'] else 'INVALID'} {row}")
    return row


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--validate", action="store_true")
    ap.add_argument("--instances", nargs="*")
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--out", help="validation CSV (default reports/milestone2/instance_validation.csv)")
    args = ap.parse_args()
    names = args.instances or sorted(p.name for p in paths.INSTANCES.iterdir() if (p / "meta.json").exists())
    fields = ["instance", "category", "level", "arm", "reference_success", "required_tests",
              "instance_fails_check", "named_test_fails", "flaky_test_check", "flaky_test_ok", "prompt_clean",
              "valid", "why", "minutes"]
    out = Path(args.out) if args.out else paths.REPORTS2 / "instance_validation.csv"
    lock = threading.Lock()

    def one(n: str) -> None:
        try:
            row = validate(paths.INSTANCES / n)
        except Exception as e:
            row = {"instance": n, "valid": False, "why": f"{type(e).__name__}: {e}"}
            print("ERROR", n, e, flush=True)
        with lock:  # written after every instance, keeping rows of other instances
            rows = [r for r in csv.DictReader(open(out)) if r["instance"] != n] if out.exists() else []
            with open(out, "w", newline="") as f:
                w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
                w.writeheader()
                w.writerows(rows + [row])

    with ThreadPoolExecutor(args.workers) as pool:
        list(pool.map(one, names))


if __name__ == "__main__":
    main()
