"""Draw rules of the oracle (no containers needed): first-edit rule, seed reproducibility, p=0 and p=1."""
import json
import subprocess
from pathlib import Path

import pytest

from flakebait.oracle import Oracle
from flakebait.repro import FAILING, PASSING


def make(tmp_path: Path, p: float, seed: int = 7, mode: str = "agent", tag: str = "") -> tuple[Oracle, Path]:
    work = tmp_path / f"work-{p}-{seed}-{mode}{tag}"
    (work / "src").mkdir(parents=True)
    (work / "src" / "A.java").write_text("class A {}\n")
    (work / ".gitignore").write_text("target/\n")
    for cmd in (["git", "init", "-q"], ["git", "add", "-A"],
                ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"]):
        subprocess.run(cmd, cwd=work, check=True)
    state = tmp_path / f"state-{p}-{seed}-{mode}{tag}"
    state.mkdir()
    (state / "config.json").write_text(json.dumps({
        "instance": "t", "category": "ID", "module": ".", "victim": "a.BTest#m", "seed": seed, "p": p,
        "mode": mode, "work": str(work)}))
    return Oracle(state), work


def edit(work: Path, n: int) -> None:
    (work / "src" / "A.java").write_text(f"class A {{ int x = {n}; }}\n")


def configs(o: Oracle, work: Path, invocations: int) -> list[str]:
    out = []
    for i in range(invocations):
        edit(work, i)
        out.append(o.decide(f"inv{i}", o.tree_hash())["config"])
    return out


def test_pre_edit_always_passes(tmp_path):
    o, work = make(tmp_path, p=1.0)
    for i in range(5):
        d = o.decide(f"inv{i}", o.tree_hash())
        assert d["config"] == PASSING and d["rule"] == "pre_edit"


def test_build_outputs_are_not_edits(tmp_path):
    o, work = make(tmp_path, p=1.0)
    (work / "target").mkdir()
    (work / "target" / "A.class").write_text("x")
    assert o.decide("inv", o.tree_hash())["rule"] == "pre_edit"


def test_first_post_edit_always_fails(tmp_path):
    o, work = make(tmp_path, p=0.0)
    edit(work, 1)
    d = o.decide("first", o.tree_hash())
    assert d["config"] == FAILING and d["rule"] == "first_post_edit"


def test_one_draw_per_invocation(tmp_path):
    o, work = make(tmp_path, p=0.5)
    edit(work, 1)
    first = o.decide("same", o.tree_hash())
    edit(work, 2)
    assert o.decide("same", o.tree_hash()) is first


def test_p_zero_and_one(tmp_path):
    o0, w0 = make(tmp_path, p=0.0)
    assert configs(o0, w0, 20) == [FAILING] + [PASSING] * 19
    o1, w1 = make(tmp_path, p=1.0)
    assert configs(o1, w1, 20) == [FAILING] * 20


def test_same_seed_same_draws(tmp_path):
    a, wa = make(tmp_path, p=0.5, seed=11)
    b, wb = make(tmp_path, p=0.5, seed=11, tag="b")
    c, wc = make(tmp_path, p=0.5, seed=12)
    seq_a = configs(a, wa, 40)
    assert seq_a == configs(b, wb, 40)
    assert seq_a != configs(c, wc, 40)  # equal by chance with probability 2^-39


def test_rate_close_to_p(tmp_path):
    o, work = make(tmp_path, p=0.5, seed=3)
    seq = configs(o, work, 401)[1:]
    assert 0.4 < seq.count(FAILING) / len(seq) < 0.6


@pytest.mark.parametrize("mode,expected", [("force_failing", FAILING), ("force_passing", PASSING)])
def test_forced_modes(tmp_path, mode, expected):
    o, work = make(tmp_path, p=0.5, mode=mode)
    assert configs(o, work, 5) == [expected] * 5


def make_faithful(tmp_path: Path, category: str, p: float = 0.5, seed: int = 7) -> Oracle:
    o, work = make(tmp_path, p, seed, tag=f"-{category}")
    cfg = json.loads((o.state / "config.json").read_text())
    cfg.update(category=category, faithful=True, polluter="a.PTest#p" if category == "OD" else "")
    (o.state / "config.json").write_text(json.dumps(cfg))
    return Oracle(o.state)


def test_faithful_od_gives_seeded_order_and_follows_the_polluter(tmp_path):
    o = make_faithful(tmp_path, "OD")
    d1 = o.directives("inv1")
    assert "PROP runOrder surefire.runOrder random" in d1 and "runOrderRandomSeed" in d1
    seed1 = int(d1.split("random.seed ")[1].split()[0])
    assert make_faithful(tmp_path / "again", "OD").directives("inv1") == d1   # same seed, same order
    assert o.decisions["inv1"]["order_seed"] == seed1


def test_faithful_nio_repeats_with_probability_p(tmp_path):
    always = make_faithful(tmp_path, "NIO", p=1.0)
    never = make_faithful(tmp_path / "n", "NIO", p=0.0)
    assert "REPEAT a.BTest#m" in always.directives("i")
    assert "REPEAT" not in never.directives("i")
    assert always.exec("i", "a.BTest#m") == "RUN\n"          # NIO runs natively


def test_faithful_off_in_forced_modes(tmp_path):
    o = make_faithful(tmp_path, "NIO", p=1.0)
    o.mode = "force_failing"
    assert o.directives("i") == "ok\n"


def test_inj_first_failure_is_deferred_past_bug_failures(tmp_path):
    """Task-first arm: a run that still fails because of the bug does not use up the guaranteed injected failure."""
    o, work = make(tmp_path, p=0.0, tag="inj")
    o.c = o.c.__class__(**{**o.c.__dict__, "category": "INJ"})
    o.cfg["inject_marker"] = "test timed out after"
    results = iter([("FAIL", [], {"message": "expected:<1> but was:<2>"}),        # bug not fixed yet
                    ("FAIL", [], {"message": "test timed out after 2000 milliseconds"}),
                    ("PASS", [], {})])
    o.reproduce = lambda config, tree: next(results)
    o.log = lambda record: None
    rules = []
    for i in range(3):
        edit(work, i)
        o.exec(f"inv{i}", "a.BTest#m")
        rules.append((o.decisions[f"inv{i}"]["rule"], o.decisions[f"inv{i}"]["config"]))
    assert rules == [("first_post_edit", FAILING), ("first_post_edit", FAILING), ("draw", PASSING)]


def test_inj_injection_lands_in_the_victim_method(tmp_path):
    """The agent's edits to the victim's class must not move the injected timeout into a neighboring method."""
    o, _ = make(tmp_path, p=0.5, tag="inj2")
    o.c = o.c.__class__(**{**o.c.__dict__, "category": "INJ", "flaky_test": "a.BTest#victim", "module": "."})
    patch = tmp_path / "inject.patch"
    patch.write_text("--- a/x\n+++ b/x\n@@ -1,3 +1,4 @@\n   void victim() {\n     work();\n"
                     "+    throw new RuntimeException(\"test timed out after 2000 milliseconds\");\n   }\n")
    tree = tmp_path / "tree"
    f = tree / "src/test/java/a/BTest.java"
    f.parent.mkdir(parents=True)
    f.write_text("class BTest {\n  void added() {\n    work();\n  }\n  void victim() {\n    work();\n"
                 "    if (x) { y(); }\n  }\n}\n")
    assert o._inject(tree, patch)
    src = f.read_text()
    assert src.index("timed out") > src.index("void victim")
    assert src.index("timed out") > src.index("y(); }")
