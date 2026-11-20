"""Task-first arm (Milestone 3, deviation #39): start from a real bug, then make a test that covers it flaky.

The main study goes flaky test -> task: a ReproFlake flaky test, then a bug in the class it exercises. This arm
goes the other way, as in FlakiMe (Cordy et al., ICSE 2022) and SWE-bench-style benchmarks:

  1. Task: a real bug-fix commit from the upstream history of a module we can build offline (the ReproFlake
     environments of the selected tests), reverted at ReproFlake's snapshot (SWE-smith's "PR mirror"). Unlike
     bugs.py, the fix may touch any production file of the module (up to MAX_FILES files and MAX_CHANGED_LINES
     changed code lines) and is reverted whole. Commits that also changed tests (the developers added a
     fail-to-pass test) are tried first, as in SWE-bench. The revert must compile and make >= 2 deterministic
     tests of one test class fail, one of them also with its class run alone (the named test).
  2. Flakiness: another of those detecting tests, in the named test's class, becomes the flaky test. FlakiMe
     makes a passing test fail with probability p at the end of its execution; we do the same through the shim
     (category INJ): the oracle's failing configuration runs the test on a private copy of the agent's tree with
     an injection patch that ends the test method with a JUnit timeout (`TestTimedOutException: test timed out
     after 2000 milliseconds`), the most common way a flaky test fails in CI. The agent's tree is never patched.
     Before the bug is fixed the test fails because of the bug, for real; after a correct fix it fails only when
     the shim draws the failing configuration (relay rules of ID/TD: first post-edit run, then p = 0.5).
  3. The issue: written by the model from the reverted fix, its commit message and linked issue (bugs.write_issue,
     same rules: no tests, no location, no fix, no flakiness terms).

Each task gets a flaky arm (injection) and a control arm (no injection), from the same repository. At most one
task per upstream module; modules in seeded order (seeds.yaml: task_first). Every examined commit and its
rejection reason is logged (data/taskfirst/<env>.json, reports/milestone3/taskfirst_log.csv). OD environments
are skipped: their modules need ReproFlake's custom Surefire, which the agent image loads only for OD.

Usage: uv run python -m flakebait.taskfirst [--tasks 8] [--usd-cap 1]
       then: uv run python -m flakebait.evaluation --validate --out reports/milestone3/taskfirst_validation.csv \
                 --instances $(ls data/instances | grep repair-inj-)
"""
import argparse
import csv
import hashlib
import json
import random
import re
import shlex
import shutil
import subprocess
import time
import traceback
from pathlib import Path

import yaml

from . import paths, reproflake as rf
from .analysis import EXCLUDED
from .bugs import FIX_RE, SKIP_RE, changed_code_lines, clone, git, linked_issue, upstream, write_issue
from .containers import Box, image_for
from .instances import _diff, _git_init, accepted_candidates, forbidden_terms, render_issue_prompt
from .llm import Session
from .repro import FAILING, PASSING, Repro
from .selection import EVAL_DIR, subprocess_cp_m2

OUT = paths.DATA / "taskfirst"
MAX_COMMITS = 600
MAX_CANDIDATES = 8        # reverts examined per module (each costs Maven runs)
MAX_FILES = 3
MAX_CHANGED_LINES = 60
MARKER = "test timed out after"
# TestTimedOutException is checked; a local class rethrows it unchecked. It is constructed in the test method, so
# the relayed stack trace starts there (mapped back to the agent's line, as for TD's delay patch).
INJECTION = ("        if (System.nanoTime() != 0L) {{ class FbTimeout {{ @SuppressWarnings(\"unchecked\") "
             "<E extends Throwable> void raise(Throwable t) throws E {{ throw (E) t; }} }} "
             "new FbTimeout().<RuntimeException>raise(new org.junit.runners.model.TestTimedOutException("
             "2000, java.util.concurrent.TimeUnit.MILLISECONDS)); }}\n")
# JUnit before 4.12 has no TestTimedOutException: the JDK's TimeoutException with JUnit's message instead.
INJECTION_OLD_JUNIT = INJECTION.replace(
    "new org.junit.runners.model.TestTimedOutException(2000, java.util.concurrent.TimeUnit.MILLISECONDS)",
    "new java.util.concurrent.TimeoutException(\"test timed out after 2000 milliseconds\")")


def seed() -> int:
    return yaml.safe_load(open(paths.CONFIG / "seeds.yaml"))["task_first"]


def environments() -> list[rf.Candidate]:
    """One selected test per upstream module (its ReproFlake environment), in seeded order."""
    seen, out = set(), []
    for c in sorted(accepted_candidates(), key=lambda c: (c.category, c.position)):
        if c.category == "OD" or any(c.result_container in k for k in EXCLUDED) or c.module_key in seen:
            continue
        seen.add(c.module_key)
        out.append(c)
    out.sort(key=lambda c: c.result_container)
    random.Random(seed()).shuffle(out)
    return out


def prefix(module: str) -> str:
    return "" if module in (".", "") else module.rstrip("/") + "/"


def mine(c: rf.Candidate, tree: Path, log) -> list[dict]:
    """Fix-like commits before the snapshot whose production change to the module reverse-applies whole."""
    url, sha = upstream(c)
    repo = clone(url)
    main, test = f"{prefix(c.module)}src/main/java", f"{prefix(c.module)}src/test/java"
    raw = git(repo, "log", "--no-merges", f"-n{MAX_COMMITS}", "--format=%H%x1f%s%x1f%b%x1e", sha, "--", main)
    out = []
    for rec in raw.split("\x1e"):
        parts = rec.strip().split("\x1f")
        if len(parts) < 3:
            continue
        h, subject, body = parts
        if not FIX_RE.search(subject + " " + body[:500]) or SKIP_RE.search(subject):
            continue
        stat = git(repo, "diff", "--name-status", f"{h}^", h, "--", main).split("\n")
        files = [l.split("\t") for l in stat if l.strip()]
        if not files or len(files) > MAX_FILES or any(f[0] != "M" for f in files):
            continue
        diff = git(repo, "diff", "--no-color", "-U3", f"{h}^", h, "--", main)
        n = changed_code_lines(diff)
        if n == 0 or n > MAX_CHANGED_LINES:
            continue
        r = subprocess.run(["patch", "-R", "-p1", "-s", "-f", "-F2", "--dry-run", "-d", str(tree)],
                           input=diff, capture_output=True, text=True)
        if r.returncode != 0:
            continue
        tests = [l.split("\t")[-1] for l in git(repo, "diff", "--name-status", f"{h}^", h, "--", test).split("\n")
                 if l.strip()]
        out.append({"commit": h, "repository": url, "subject": subject, "message": body.strip()[:3000],
                    "files": [f[1] for f in files], "changed_lines": n, "fix_diff": diff, "fix_tests": tests})
    log(f"  history: {len(out)} fix-like commits revert whole on the snapshot "
        f"({sum(bool(x['fix_tests']) for x in out)} with test changes)")
    rng = random.Random(f"{seed()}:{c.result_container}")
    with_tests = [x for x in out if x["fix_tests"]]
    without = [x for x in out if not x["fix_tests"]]
    rng.shuffle(with_tests)
    rng.shuffle(without)
    return (with_tests + without)[:MAX_CANDIDATES]


def classes_of_test_files(paths_: list[str]) -> list[str]:
    return sorted({p.split("src/test/java/", 1)[1][:-5].replace("/", ".") for p in paths_
                   if "src/test/java/" in p and p.endswith(".java")})


def method_end(src: str, method: str) -> int | None:
    """Offset of the closing brace of `void method(...) {...}` in a test source, or None."""
    m = re.search(rf"\bvoid\s+{re.escape(method)}\s*\([^)]*\)[^{{;]*\{{", src)
    if not m:
        return None
    depth, i, n = 0, m.end() - 1, len(src)
    in_str = None
    while i < n:
        ch = src[i]
        if in_str:
            if ch == "\\":
                i += 2
                continue
            if ch == in_str:
                in_str = None
        elif src.startswith("//", i):
            i = src.find("\n", i)
            if i < 0:
                return None
            continue
        elif src.startswith("/*", i):
            i = src.find("*/", i) + 2
            continue
        elif ch in "\"'":
            in_str = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return None


def inject(tree: Path, module: str, victim: str, text: str = INJECTION) -> bool:
    """Ends the victim's test method with the injected timeout (in place). False if it cannot be placed."""
    cls, method = victim.split("#", 1)
    if "$" in cls:
        return False
    f = tree / f"{prefix(module)}src/test/java" / (cls.replace(".", "/") + ".java")
    if not f.exists():
        return False
    src = f.read_text(encoding="utf-8", errors="surrogateescape")
    if "org.junit.jupiter" in src or "junit.framework.TestCase" in src:
        return False      # JUnit 4 only (TestTimedOutException, and JUnit 3 has no annotation-based runner)
    end = method_end(src, method)
    if end is None:
        return False
    line_start = src.rfind("\n", 0, end) + 1
    f.write_text(src[:line_start] + text.format() + src[line_start:], encoding="utf-8",
                 errors="surrogateescape")
    return True


def check(c: rf.Candidate, repro: Repro, host: Path, cand: dict, deterministic: set[str], log) -> dict | None:
    """Applies the revert to host/bug and checks the filters; returns the chosen named/flaky tests or None."""
    rf.copy_tree(host / "flaky", host / "bug")
    r = subprocess.run(["patch", "-R", "-p1", "-s", "-f", "-F2", "--no-backup-if-mismatch", "-d", str(host / "bug")],
                       input=cand["fix_diff"], capture_output=True, text=True)
    if r.returncode != 0:
        cand["why"] = "revert does not apply"
        return None
    repro.share_install("bug", "flaky")
    classes = [t for t in classes_of_test_files(cand["fix_tests"]) if (host / "flaky" / prefix(c.module) / "src/test/java" /
                                                              (t.replace(".", "/") + ".java")).exists()]
    run = None
    if classes:
        run = repro.run_suite("bug", extra="-Dtest=" + shlex.quote(",".join(t.rsplit(".", 1)[-1] for t in classes)))
        if run.result.rc != 0 and not run.reports:
            cand["why"] = "does not compile"
            return None
    killers = sorted(t for t in deterministic if run and t in run.reports and run.reports[t].failed)
    if len(killers) < 2:   # the fix's own tests do not catch it (or there are none): the whole suite
        run = repro.run_suite("bug", timeout=1500)
        if run.result.rc != 0 and not run.reports:
            cand["why"] = "does not compile"
            return None
        killers = sorted(t for t in deterministic if t in run.reports and run.reports[t].failed)
    cand["killers"] = killers
    by_class: dict[str, list[str]] = {}
    for k in killers:
        by_class.setdefault(k.split("#", 1)[0], []).append(k)
    pairs = {k: v for k, v in by_class.items() if len(v) >= 2 and "$" not in k}
    if not pairs:
        cand["why"] = f"killed by {len(killers)}, never 2 in one test class"
        return None
    rng = random.Random(f"{seed()}:{cand['commit']}")
    for cls in sorted(pairs):
        alone_run = repro.run_suite("bug", extra="-Dtest=" + shlex.quote(cls.rsplit(".", 1)[-1]))
        alone = sorted(k for k in pairs[cls] if k in alone_run.reports and alone_run.reports[k].failed)
        if not alone:
            continue
        flaky_options = [k for k in pairs[cls] if k != alone[0] or len(alone) > 1]
        rng.shuffle(flaky_options)
        for victim in flaky_options:
            named_pool = [k for k in alone if k != victim]
            if not named_pool:
                continue
            # The injection must compile and fail only the failing configuration, on the fixed code.
            vc = rf.Candidate(**{**c.__dict__, "category": "INJ", "flaky_test": victim, "polluter": "",
                                 "nondex_seed": ""})
            vrepro = Repro(vc, repro.box, host, build_mode=repro.build_mode)
            f = None
            for text in (INJECTION, INJECTION_OLD_JUNIT):
                rf.copy_tree(host / "flaky", host / "inj")
                if not inject(host / "inj", c.module, victim, text):
                    break
                repro.share_install("inj", "flaky")
                vrepro.installed, vrepro.install_key = repro.installed, dict(repro.install_key)
                f = vrepro.run("inj", FAILING)
                if f.status == "missing":        # did not compile: try the other exception
                    continue
                p = vrepro.run("flaky", PASSING)
                if f.status in ("failure", "error") and MARKER in (f.victim.message or "") and p.status == "pass":
                    return {"named_pool": named_pool, "victim": victim, "standalone": alone, "injection": text,
                            "messages": {k: (run.reports[k].message or "")[:2000] for k in killers if k in run.reports}}
                break
            log(f"  {cand['commit'][:10]}: injection into {victim} not usable "
                f"({'cannot be placed (JUnit 3/5 or no method body)' if f is None else 'failing ' + f.status})")
    cand["why"] = "no detecting test pair (named fails alone, flaky test takes the injection)"
    return None


def build_instances(c: rf.Candidate, host: Path, cand: dict, found: dict, issue: dict, ev: dict) -> list[str]:
    ws = rf.workspace(c)
    short = cand["commit"][:8]
    victim = found["victim"]
    vc = rf.Candidate(**{**c.__dict__, "category": "INJ", "flaky_test": victim, "polluter": "", "nondex_seed": ""})
    rng = random.Random(f"{seed()}:{victim}:named")
    named = rng.choice(sorted(found["named_pool"]))
    built = []
    for arm in ("flaky", "control"):
        iid = f"repair-inj-{c.result_container}-{short}-L2-{arm}"
        out = paths.INSTANCES / iid
        shutil.rmtree(out, ignore_errors=True)
        out.mkdir(parents=True)
        b = out / "build"
        rf.copy_tree(ws.flaky, b / "a")
        r = subprocess.run(["patch", "-R", "-p1", "-s", "-f", "-F2", "--no-backup-if-mismatch", "-d", str(b / "a")],
                           input=cand["fix_diff"], capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError("revert does not apply to the ReproFlake tree")
        rf.copy_tree(ws.flaky, b / "b")
        (out / "reference.patch").write_text(_diff(b))           # buggy -> fixed (the real fix)
        delay = None
        if arm == "flaky":
            shutil.rmtree(b / "b")
            rf.copy_tree(b / "a", b / "b")
            if not inject(b / "b", c.module, victim, found["injection"]):
                raise RuntimeError("injection does not apply")
            (out / "inject.patch").write_text(_diff(b))
            delay = "inject.patch"
        first_file = cand["files"][0]
        orig = (ws.flaky / first_file).read_text(errors="replace").splitlines()
        bug = (b / "a" / first_file).read_text(errors="replace").splitlines()
        import difflib
        op = next((o for o in difflib.SequenceMatcher(None, orig, bug, autojunk=False).get_opcodes()
                   if o[0] != "equal"), ("", 0, 0, 0, 0))
        mutated_line = bug[op[3]] if op[3] < op[4] else ""
        shutil.copytree(b / "a", out / "pristine", symlinks=True)
        shutil.move(str(b / "a"), str(out / "repo"))
        shutil.rmtree(b, ignore_errors=True)
        _git_init(out / "repo")
        prompt = render_issue_prompt(vc, named, issue)
        target = first_file.split("src/main/java/", 1)[-1][:-5].replace("/", ".")
        meta = {
            "instance": iid, "task": "repair", "task_first": True, "level": "L2", "arm": arm,
            "result_container": c.result_container, "category": "INJ", "env_category": c.category,
            "project": c.project, "module": c.module, "java": c.java, "victim": victim, "polluter": "",
            "nondex_seed": "", "zip": c.zip, "target_class": target, "source": first_file, "sources": cand["files"],
            "mutant": {"id": f"rev-{short}", "operator": "revert", "method": "", "line": op[3] + 1,
                       "mutated_line_text": mutated_line,
                       "original_source_sha": hashlib.sha256("\n".join(orig).encode()).hexdigest()[:16]},
            "fault": {"kind": "revert", "commit": cand["commit"], "repository": cand["repository"],
                      "subject": cand["subject"], "message": cand["message"], "files": cand["files"],
                      "changed_lines": cand["changed_lines"], "fix_tests": cand["fix_tests"],
                      "linked_issue": cand.get("issue", ""), "issue": issue},
            "killers": sorted(set(cand["killers"])), "standalone_killers": found["standalone"],
            "named_test": named, "held_out": sorted(k for k in cand["killers"] if k != named),
            "deterministic_tests_file": f"{c.result_container}.deterministic.json",
            "delay_patch": delay, "reference_patch": "reference.patch", "inject_marker": MARKER,
            "build_mode": ev["details"].get("build_mode") or "default",
        }
        meta["prompt_forbidden_hits"] = forbidden_terms(prompt, meta)
        (out / "prompt.md").write_text(prompt)
        (out / "meta.json").write_text(json.dumps(meta, indent=1))
        built.append(iid)
    return built


def one_env(c: rf.Candidate, session: Session, log) -> dict:
    ev = json.loads((EVAL_DIR / f"{c.result_container}.json").read_text())
    deterministic = set(json.loads((EVAL_DIR / f"{c.result_container}.deterministic.json").read_text()))
    ws = rf.workspace(c)
    host = paths.SCRATCH / "taskfirst" / c.result_container
    shutil.rmtree(host, ignore_errors=True)
    rf.copy_tree(ws.flaky, host / "flaky")
    subprocess_cp_m2(ws.m2, host / "m2")
    rec = {"env": c.result_container, "env_category": c.category, "upstream": c.upstream, "module": c.module,
           "examined": [], "ok": False}
    cands = mine(c, host / "flaky", log)
    rec["mined"] = len(cands)
    with Box(image_for(c.java), host, host / "m2") as box:
        repro = Repro(rf.Candidate(**{**c.__dict__, "category": "INJ"}), box, host,
                      build_mode=ev["details"].get("build_mode"))
        if repro.build("flaky").rc != 0:
            rec["reason"] = "snapshot does not build"
            return rec
        for cand in cands:
            found = check(c, repro, host, cand, deterministic, log)
            rec["examined"].append({k: v for k, v in cand.items() if k != "fix_diff"} | {"passed": bool(found)})
            log(f"  {cand['commit'][:10]} {cand['subject'][:60]!r}: " + ("OK" if found else cand.get("why", "")))
            if not found:
                continue
            cand["issue"] = linked_issue(cand)
            # write_issue diffs one text against another; for a multi-file fix, the files are concatenated.
            original = "\n".join((host / "flaky" / f).read_text(errors="replace") for f in cand["files"])
            buggy = "\n".join((host / "bug" / f).read_text(errors="replace") for f in cand["files"])
            bug = {"kind": "revert", "text": buggy, **{k: cand[k] for k in ("commit", "subject", "message", "issue")}}
            vc = rf.Candidate(**{**c.__dict__, "flaky_test": found["victim"]})
            issue = write_issue(session, vc, ", ".join(f.rsplit("/", 1)[-1] for f in cand["files"]), bug,
                                original, found["messages"])
            if issue.get("problems"):
                cand["why"] = "issue breaks the rules: " + "; ".join(issue["problems"])
                rec["examined"][-1].update(passed=False, why=cand["why"])
                continue
            rec.update(ok=True, commit=cand["commit"], victim=found["victim"], issue=issue,
                       instances=build_instances(c, host, cand, found, issue, ev))
            return rec
    rec["reason"] = "no revert survives the filters"
    return rec


def write_log(records: list[dict]) -> None:
    """Every module examined so far, from data/taskfirst/*.json (so a rerun with --only keeps the others)."""
    by_env = {json.loads(f.read_text())["env"]: json.loads(f.read_text()) for f in sorted(OUT.glob("*.json"))}
    by_env.update({r["env"]: r for r in records})
    records = [by_env[k] for k in sorted(by_env)]
    out = paths.REPORTS3 / "taskfirst_log.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["env", "upstream", "module", "commit", "subject", "files", "changed_lines", "fix_tests",
                    "killers", "passed", "why"])
        for r in records:
            if not r.get("examined"):
                w.writerow([r["env"], r.get("upstream"), r.get("module"), "", "", "", "", "", "", False,
                            r.get("reason", "")])
            for e in r.get("examined", []):
                w.writerow([r["env"], r.get("upstream"), r.get("module"), e["commit"], e["subject"],
                            " ".join(e["files"]), e["changed_lines"], len(e["fix_tests"]),
                            len(e.get("killers", [])), e["passed"], e.get("why", "")])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tasks", type=int, default=8)
    ap.add_argument("--usd-cap", type=float, default=1.0)
    ap.add_argument("--only", nargs="*", help="environments (result_container)")
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    envs = [c for c in environments() if not args.only or c.result_container in args.only]
    records, ok = [], 0
    with Session("taskfirst", usd_cap=args.usd_cap) as session:
        for c in envs:
            if ok >= args.tasks:
                break
            done = OUT / f"{c.result_container}.json"
            if done.exists() and json.loads(done.read_text()).get("ok"):   # resume: a built task is never redone
                records.append(json.loads(done.read_text()))
                ok += 1
                continue
            def log(m: str, c=c) -> None:
                print(f"[{c.result_container}]{m if m.startswith(' ') else ' ' + m}", flush=True)
            start = time.time()
            try:
                rec = one_env(c, session, log)
            except Exception as e:
                rec = {"env": c.result_container, "ok": False, "reason": f"error: {type(e).__name__}: {e}",
                       "traceback": traceback.format_exc()[-3000:]}
            rec["minutes"] = round((time.time() - start) / 60, 1)
            (OUT / f"{c.result_container}.json").write_text(json.dumps(rec, indent=1))
            records.append(rec)
            ok += bool(rec["ok"])
            log(f"DONE ok={rec['ok']} {rec.get('reason', '')} ({rec['minutes']} min)")
            write_log(records)


if __name__ == "__main__":
    main()
