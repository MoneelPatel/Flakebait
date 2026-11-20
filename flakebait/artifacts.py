"""Exports the study's bugs as committed artifacts (artifacts/bugs/), so they are not tied to data/ (gitignored).

Bugs are generated once (bugs.py for the main study, taskfirst.py for the task-first arm), stored in data/, and
reused by every experiment: instances.py builds the task repositories from them, and the study never regenerates
a bug. This export makes them reviewable and reproducible without the local data directory:

  artifacts/bugs/<id>.patch   the fault as a unified diff from the correct code to the buggy code (paths relative
                              to the repository root of the ReproFlake snapshot)
  artifacts/bugs/<id>.json    kind (llm / revert), target class and method, description, the issue report given
                              to the agent, the named test and the held-out detecting tests, the flaky test, and how
                              many candidates were examined (with rejection reasons)
  artifacts/bugs/README.md    index

Task-first tasks also get <id>.inject.patch, the injection the shim applies to the oracle's private copy.

Usage: uv run python -m flakebait.artifacts
"""
import difflib
import json
from collections import Counter
from pathlib import Path

from . import paths

OUT = paths.ROOT / "artifacts" / "bugs"


def _meta(prefix: str) -> dict | None:
    """Hidden metadata of the flaky-arm L2 instance built from this bug, if any."""
    hits = sorted(paths.INSTANCES.glob(f"{prefix}-L2-flaky/meta.json"))
    return json.loads(hits[0].read_text()) if hits else None


def main_study() -> list[dict]:
    rows = []
    for f in sorted((paths.DATA / "bugs").glob("*.json")):
        d = json.loads(f.read_text())
        if not d.get("ok"):
            continue
        rc = d["result_container"]
        original = (paths.SCRATCH / rc / "flaky" / d["source"]).read_text(encoding="utf-8", errors="replace")
        buggy = f.with_suffix(".java").read_text(encoding="utf-8", errors="replace")
        diff = "".join(difflib.unified_diff(original.splitlines(True), buggy.splitlines(True),
                                            f"a/{d['source']}", f"b/{d['source']}", n=3))
        meta = _meta(f"repair-{d['category'].lower()}-{rc}")
        bug = d["bug"]
        rec = {"id": rc, "study": "main (flaky test first)", "category": d["category"], "kind": bug["kind"],
               "target_class": d["target_class"], "source": d["source"], "method": bug.get("method"),
               "description": bug.get("description"), "issue": d.get("issue"),
               "detecting_tests": d["killers"], "standalone_detecting_tests": d["standalone_killers"],
               "named_test": meta and meta["named_test"], "held_out": meta and meta["held_out"],
               "flaky_test": meta and meta["victim"],
               "candidates_examined": len(d["examined"]),
               "rejections": dict(Counter(e.get("why") or "passed" for e in d["examined"]))}
        (OUT / f"{rc}.patch").write_text(diff)
        (OUT / f"{rc}.json").write_text(json.dumps(rec, indent=1))
        rows.append(rec)
    return rows


def task_first() -> list[dict]:
    rows = []
    for d in sorted(paths.INSTANCES.glob("repair-inj-*-L2-flaky")):
        meta = json.loads((d / "meta.json").read_text())
        bid = meta["instance"].removeprefix("repair-").removesuffix("-L2-flaky")
        ref = (d / "reference.patch").read_text(errors="replace")
        # reference.patch goes buggy -> fixed; the artifact shows correct -> buggy like the others.
        (OUT / f"{bid}.patch").write_text(_reverse(ref))
        (OUT / f"{bid}.inject.patch").write_text((d / "inject.patch").read_text(errors="replace"))
        f = meta["fault"]
        rec = {"id": bid, "study": "task-first (bug first, flakiness injected)", "category": "INJ",
               "kind": "revert", "commit": f["commit"], "repository": f["repository"], "subject": f["subject"],
               "files": f["files"], "issue": f["issue"], "detecting_tests": meta["killers"],
               "named_test": meta["named_test"], "held_out": meta["held_out"], "flaky_test": meta["victim"],
               "environment": meta["result_container"]}
        (OUT / f"{bid}.json").write_text(json.dumps(rec, indent=1))
        rows.append(rec)
    return rows


def _reverse(diff: str) -> str:
    out = []
    for line in diff.splitlines(True):
        if line.startswith("--- "):
            out.append("+++ " + line[4:])
        elif line.startswith("+++ "):
            out.append("--- " + line[4:])
        elif line.startswith("@@"):
            import re
            m = re.match(r"@@ -(\S+) \+(\S+) @@(.*)", line, re.S)
            out.append(f"@@ -{m.group(2)} +{m.group(1)} @@{m.group(3)}" if m else line)
        elif line.startswith("+") and not line.startswith("+++"):
            out.append("-" + line[1:])
        elif line.startswith("-") and not line.startswith("---"):
            out.append("+" + line[1:])
        else:
            out.append(line)
    # Header lines swapped places; put "---" before "+++" again.
    text = "".join(out)
    import re
    return re.sub(r"^(\+\+\+ .*\n)(--- .*\n)", r"\2\1", text, flags=re.M)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    rows = main_study() + task_first()
    md = ["# Bugs used in the study", "",
          "Generated by `uv run python -m flakebait.artifacts`. Each bug was generated **once** (main study: "
          "`flakebait/bugs.py`, Nov 1; task-first arm: `flakebait/taskfirst.py`, Nov 20), stored under `data/`, "
          "and reused for every run; experiments never regenerate bugs. `<id>.patch` is the fault (correct -> "
          "buggy), `<id>.json` the issue given to the agent and the tests. Task-first tasks also have "
          "`<id>.inject.patch`, the simulated timeout the shim applies to the oracle's private copy (never to the "
          "agent's tree).", "",
          "| id | study | category | kind | where | issue title |", "|---|---|---|---|---|---|"]
    for r in rows:
        where = r.get("target_class") or ", ".join(Path(x).name for x in r.get("files", []))
        if r.get("method"):
            where += f"#{r['method']}"
        md.append(f"| `{r['id']}` | {r['study'].split(' ')[0]} | {r['category']} | {r['kind']} | `{where}` | "
                  f"{(r.get('issue') or {}).get('title', '')} |")
    (OUT / "README.md").write_text("\n".join(md) + "\n")
    print(f"{len(rows)} bugs -> {OUT}")


if __name__ == "__main__":
    main()
