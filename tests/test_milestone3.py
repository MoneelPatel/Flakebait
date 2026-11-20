"""Pure parts of the Milestone 3 code: task-first injection (taskfirst.py), exposure with an injection marker,
agreement (annotation.py) and the mixed-effects model (stats.py); no containers."""
import json
import math
import random

from flakebait.annotation import kappa
from flakebait.exposure import analyze
from flakebait.stats import cluster_bootstrap, glmm, rate
from flakebait.taskfirst import INJECTION, INJECTION_OLD_JUNIT, MARKER, inject, method_end, classes_of_test_files

TEST_SRC = """package a;
import org.junit.Test;
public class BTest {
    @Test
    public void testOther() { int x = 1; }

    @Test
    public void testIt() throws Exception {
        String s = "a { brace } in a string";  // and { in a comment
        /* block { comment */
        if (s.isEmpty()) {
            throw new IllegalStateException();
        }
        org.junit.Assert.assertEquals('}', '}');
    }
}
"""


def test_method_end_skips_braces_in_strings_and_comments():
    end = method_end(TEST_SRC, "testIt")
    assert end is not None and TEST_SRC[end] == "}"
    assert TEST_SRC[:end].rstrip().endswith("org.junit.Assert.assertEquals('}', '}');")
    assert method_end(TEST_SRC, "missing") is None


def test_inject_ends_the_test_method(tmp_path):
    f = tmp_path / "src/test/java/a/BTest.java"
    f.parent.mkdir(parents=True)
    f.write_text(TEST_SRC)
    assert inject(tmp_path, ".", "a.BTest#testIt")
    out = f.read_text()
    lines = out.splitlines()
    i = next(n for n, l in enumerate(lines) if "TestTimedOutException" in l)
    assert lines[i + 1].strip() == "}" and "assertEquals" in lines[i - 1]
    assert out.count("TestTimedOutException") == 1 and "testOther() { int x = 1; }" in out
    # Only one line is added, so the relay's line map stays a one-line shift.
    assert len(lines) == len(TEST_SRC.splitlines()) + 1


def test_injection_variants_and_refusals(tmp_path):
    assert "TestTimedOutException(2000" in INJECTION and "TimeoutException(\\\"" not in INJECTION.format()
    assert MARKER in INJECTION_OLD_JUNIT.format() and "TestTimedOutException" not in INJECTION_OLD_JUNIT
    f = tmp_path / "src/test/java/a/CTest.java"
    f.parent.mkdir(parents=True)
    f.write_text(TEST_SRC.replace("org.junit.Test", "org.junit.jupiter.api.Test").replace("BTest", "CTest"))
    assert not inject(tmp_path, ".", "a.CTest#testIt")              # JUnit 5: not supported
    assert not inject(tmp_path, ".", "a.BTest$Inner#testIt")        # nested class
    assert classes_of_test_files(["m/src/test/java/a/BTest.java", "m/src/main/java/a/B.java"]) == ["a.BTest"]


def test_exposure_counts_only_the_injected_failure(tmp_path):
    (tmp_path / "oracle").mkdir()
    events = [{"event": "exec", "phase": "main", "verdict": "FAIL", "message": "expected:<1> but was:<2>"},
              {"event": "exec", "phase": "main", "verdict": "FAIL", "message": "test timed out after 2000 milliseconds"}]
    (tmp_path / "oracle" / "oracle_log.jsonl").write_text("\n".join(json.dumps(e) for e in events))
    out = analyze(tmp_path, "a.BTest#testIt", MARKER)
    assert out["main_flaky_failures"] == 1
    assert analyze(tmp_path, "a.BTest#testIt")["main_flaky_failures"] == 2


def test_kappa():
    assert kappa(["yes", "no", "yes", "n/a"], ["yes", "no", "yes", "n/a"]) == 1.0
    assert kappa(["yes", "", "no"], ["yes", "no", "no"]) == 1.0      # unlabeled items are skipped
    k = kappa(["yes", "yes", "no", "no"], ["yes", "no", "yes", "no"])
    assert abs(k) < 1e-9
    assert kappa(["", ""], ["yes", "no"]) is None


def test_glmm_recovers_a_known_effect():
    rng = random.Random(3)
    y, X, g = [], [], []
    for grp in range(30):
        u = rng.gauss(0, 0.8)
        x = grp % 2
        for _ in range(8):
            p = 1 / (1 + math.exp(-(-0.5 + 1.5 * x + u)))
            y.append(rng.random() < p)
            X.append([1, x])
            g.append(grp)
    fit = glmm(y, X, g, ["int", "x"])
    b = fit["terms"][1]["log_odds"]
    assert 0.5 < b < 2.8 and fit["terms"][1]["or_lo"] < math.exp(1.5) < fit["terms"][1]["or_hi"]


def test_cluster_bootstrap_interval_contains_point():
    rows = [{"test": f"t{i // 3}", "v": i % 2} for i in range(30)]
    p, lo, hi = cluster_bootstrap(rows, "test", rate(lambda r: r["v"]), reps=300)
    assert lo <= p <= hi and abs(p - 0.5) < 1e-9
