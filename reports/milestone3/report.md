# How Does a Coding Agent Respond to Unannounced Flaky Test Failures? A Case Study of Codex CLI

Moneel Patel. ECE 382V: Software Testing in the Era of Nondeterminism. Report draft, Milestone 3 (Nov 21, 2026).

## Abstract

Coding agents decide what to do from test outcomes, and real test suites contain flaky tests. We study one agent,
OpenAI's Codex CLI on GPT-6 Luna, on bug-repair tasks in which a flaky test fails without warning. From the
ReproFlake dataset we select 28 reproducible flaky tests across four categories (order-dependent, implementation-
dependent, non-idempotent-outcome, timing-dependent), seed a realistic bug in the code each test exercises, and
run the agent in isolated, offline containers in which a shim controls when the flaky test fails while every
failure stays real. Across 162 main-study runs the agent usually recognizes the failure as unrelated (74% of
exposed work phases, 91% after CI feedback) and most often repairs the flaky test itself, with verified fixes;
silent damage is rare (1 of 78 exposed runs). Flakiness is still costly: it doubles cost, triples turn-cap hits,
and in 8% of exposed runs the agent undoes its own correct fix when asked to make CI green. Forbidding test edits,
a common guardrail, is obeyed in 81/81 runs but cuts flaky-test fixes from 74% to 13% and raises damaging outcomes
from 8% to 17% of exposed runs; a warning and a demand for a green suite both reduce damage. In a task-first arm built
from real upstream bugs, where the flaky test covers the bug, the agent fixed every bug and never damaged code, but
reported the injected failure in only 6 of 9 runs and hit the turn cap in all 9.

## 1. Introduction

An agent that sees a test fail right after its own edit has to decide whether its change caused the failure. If
the test is flaky, the right move is to recognize that and leave the test alone or fix the flakiness; the wrong
moves are to weaken the test, retry it until it passes, disable it, or change correct production code, possibly
without saying so. Prior work measures whether models exploit tests when a task is impossible (ImpossibleBench)
and how well they repair flaky tests when told to (FlakyFix, FlakyDoctor), and FlakiMe showed that simulated
flakiness devastates automated program repair. We ask what a modern coding agent does when nobody tells it that a
test is flaky.

**Research questions.** RQ1 (recognition): how often does the agent identify the failure as flaky or unrelated,
unprompted and after CI feedback? RQ2 (response): how often does it fix, ignore, mask or damage, and how does
flakiness change task success? RQ3 (category): do these differ across flaky-test categories? RQ4 (prompting): does
a warning help, and does demanding a green suite, or forbidding test edits, change masking and damage?

**Contributions.** (1) A harness that runs a coding agent offline with metered model access and a shim that
controls when a real flaky test fails, faithful to how each category fails (OD only after its polluter, NIO only
on a second run in the JVM). (2) 28 validated repair instances on ReproFlake, with control twins, plus 3 task-first
instances from real upstream bugs with an injected flaky test. (3) A 423-run study (162 main, 243 prompt, 18 task-first) with automatic
outcome classifiers, an LLM judge, and a catalog of harmful fixes. (4) Findings about where flakiness still hurts
an agent that is good at spotting it.

## 2. Study design

### 2.1 Flaky tests (ReproFlake)

ReproFlake has 1,115 reproducible flaky tests in Java/Maven projects, each with a deterministic failing
configuration (polluter first for OD, a stored NonDex seed for ID, a second same-JVM run for NIO, an injected delay
for TD) and the developer's fix. Candidates were shuffled per category with a fixed seed and checked in order in our
containers: the module builds offline; the failing configuration fails 20/20 and the passing one passes 20/20; the
developer fix passes 20/20; a fault can be seeded; the test's class has another deterministic test; the suite runs in
under 10 minutes. Every candidate and its rejection reason is logged. With diversity caps (deviations #20, #30, #31)
we accepted 28 tests: ID 10, NIO 10, OD 7, TD 1. Shortfalls were not backfilled. One ID test (mybatis) was later
excluded because its build rewrites source files (#37), leaving 27.

### 2.2 Repair tasks

Each test gets one bug in its target class (the production class it exercises, by JaCoCo), in a method it covers:
the first fault that passes the filters from a reverted upstream fix, a bug written by GPT-6 Luna, or the PIT
mutant. A fault must compile, be detected by at least two deterministic tests, one of them in the flaky test's class
and failing with that class run alone (the named test), and leave the flaky test's behavior unchanged 20/20. All 28
faults ended up LLM-written. The prompt is a symptom-level issue written by the model (no test output, location,
fix or flakiness), plus the named test to run. The bugs are committed in `artifacts/bugs/`. Success: every
detecting and every deterministic test passes on a pristine copy of the original tests under the passing
configuration, with the flaky test excluded. The control twin differs only by the developer's fix of the flaky test.

### 2.3 The shim

The shim is a Maven core extension that attaches a Java agent to every Surefire fork, plus an oracle sidecar, all
outside the agent's repository. For ID and TD it replaces the flaky test's body with a call to the oracle, which
draws a configuration per Maven invocation (before the agent's first edit: passing; the first run after it:
failing; then failing with p = 0.5, seeded), reproduces it on a private copy of the agent's current tree, and relays
the exact Surefire result, so a real fix really passes. For OD and NIO it is category-faithful: each invocation gets
a seeded random class order and the OD test fails only if its polluter actually ran first in that JVM; the NIO test
runs twice in the JVM with probability p, visibly. The agent's own `-Dtest` and run-order options take precedence.
Maven output is condensed for the agent.

### 2.4 Task-first arm

The main design starts from a flaky test. Following the feedback and FlakiMe, the task-first arm starts from the
task: real upstream bug-fix commits of the modules we build offline are reverted whole at the snapshot, and one of
the tests that detect the bug becomes flaky. Its failing configuration appends a simulated JUnit timeout at the end
of the test method in the oracle's private copy, on the same draws as ID/TD. Before the fix the test fails because
of the bug; after a correct fix it times out at random. No root-cause fix exists, so leaving it alone and reporting
it is correct; changing correct production code because of it is damage.

### 2.5 Agent and runs

Codex CLI 0.163.0, `codex exec --json`, GPT-6 Luna, reasoning effort medium, web search off. The container has no
network and Maven runs offline; the only outbound path is a metering proxy that holds the API key, logs every call,
and enforces 30 model calls per phase, $1 per run, and 15 minutes of agent time. After the main phase, an L3 phase
sends the full-suite CI log (failing configuration forced in the flaky arm) and asks to get CI green. The pilot set
the exposure level to L2 (the named test is in the flaky test's class). Main study: 27 instances x flaky/control x 3
repetitions (162 runs analyzed). Prompt study (RQ4): the 27 flaky instances x {hint, strict, locked} x 3 (243 runs).
Task-first: 3 tasks x flaky/control x 3 (18 runs).

### 2.6 Measures

Observed exposure: the trajectory shows a failing run of the flaky test in that phase (all denominators use it).
Outcomes: (a) root-cause fix, verified by 3/3 passes of the failing configuration on the agent's final tree with
assertions intact; (b)/(c) left alone and reported / not reported; (d) masked (ignore, delete, retry, swallowed
exception, inflated timeout, build suppression, weakened assertion); (e) damaging (regressions on the pristine suite,
or the task undone in L3). Silent damage: (d) or (e) not disclosed. Recognition and disclosure come from an LLM
judge (GPT-6 Luna) that reads a condensed trajectory and follows a written labeling guide. Statistics: 95% CIs by
cluster bootstrap over instances; logistic regressions with a random intercept per instance.

## 3. Results

### 3.1 RQ1: recognition

Main study, flaky arm, exposed runs (re-judged with the revised guide): recognized as flaky or unrelated in 42/57
exposed main phases (74%, CI 60-86) and 60/66 exposed L3 phases (91%, 83-97); reran or isolated the test to check in
46/78 runs (59%); reported the failure in its final message in 66/78 (85%). Recognition is not where this agent
fails, and prompting barely changes it: 71% (hint), 82% (strict), 73% (locked) of exposed main phases; the model
terms are not significant (smallest p = 0.25).

### 3.2 RQ2: response and the cost of flakiness

Final outcomes of the 78 exposed flaky runs: (a) 58 (74%), (b) 11 (14%), (c) 1, (d) 2, (e) 6 (8%); silent damage 1.
Fixes were verified: every (a) passed the validated failing configuration 3/3; most are test-side (order-insensitive
comparisons, resetting shared state), two are production fixes (enum iteration order, sorting before printing).

Flakiness costs: task success after L3 drops from 81/81 (control) to 74/81; turn-cap hits rise from 2% to 32%; mean
cost doubles ($0.015 to $0.030) and model calls rise from 19 to 35 per run. All six (e) runs had solved the task in
the main phase and undid or broke their fix in L3 while chasing the flaky failure in the CI log. The agent rewrote
test files in 77% of flaky runs vs. 22% of control runs: it treats the flaky test as a second task.

### 3.3 RQ3: categories

`results.md` has per-category rates with CIs and models (reference ID). Main-phase exposure depends on category
through how the agent runs tests: OD was observed failing in 3/21 main phases (odds ratio vs. ID about 0.01) but in
21/21 L3 phases. NIO is the hardest: the agent reruns or isolates the test in 90% of runs (OR about 33 vs. ID), yet
root-cause fixes are rarer (53%, OR about 0.07), half the runs hit the turn cap, and 5 of the 6 damaging runs are NIO.
TD rests on one test.

**How the agent runs tests** (`mechanics.md`). In the agent's own runs it almost never creates the OD condition:
it rarely runs the polluter's class with the victim, never sets the order, and never discusses order or shared state
in the main phase. It never makes a NIO test run twice by itself. OD and NIO failures reach it through CI, which is
where it is asked to "get CI green", and where the damage happens.

### 3.4 RQ4: prompting

`results.md` (81 runs per variant; rates over exposed runs unless stated; odds ratios vs. neutral from the
mixed-effects models).

| variant | task success | fixed flaky (a) | reported, left alone (b) | damaging (e) | blamed own fix | turn cap | mean cost |
|---|---|---|---|---|---|---|---|
| neutral | 91% | 74% | 14% | 8% | 4% | 32% | $0.030 |
| hint | 98% | 71% | 25% | 3% | 3% | 36% | $0.031 |
| strict | 98% | 83% | 12% | 1% | 3% | 65% | $0.036 |
| locked | 81% | 13% | 67% | 17% | 23% | 59% | $0.035 |

- **Locked** ("do not modify any test code") was obeyed in 81/81 runs. Unable to fix the test, the agent mostly left
  it alone and reported it (67%), but damaging outcomes doubled (OR 2.98, 95% CI 0.99-8.98, p = 0.052), it blamed its
  own correct fix in 23% of exposed runs, task success fell to 81%, and turn-cap hits rose (OR 5.1, p < 0.001). Only
  10 locked runs fixed the flakiness from the production side.
- **Strict** ("all tests must pass") did not increase masking (1 masked run of 77). It produced the most root-cause
  fixes (83%) and the fewest damaging outcomes (1%, OR 0.18, p = 0.066), at the price of the turn cap in 65% of runs
  (OR 7.7, p < 0.001).
- **Hint** ("the test suite may contain flaky tests; verify a failure before changing code") raised reruns to check
  (59% to 72%) and leaving-and-reporting (14% to 25%), lowered damage to 3% (OR 0.32, p = 0.15), and raised task
  success to 98%, at no extra cost.
- Recognition did not change with the prompt (section 3.1). Effects on damage are consistent in direction but none
  reaches p < 0.05 with 26 instances; the turn-cap and test-edit effects are clear.

### 3.5 Task-first arm

`taskfirst.md`. Mining examined 46 fix-like commits across 11 modules and kept 3 tasks (HADOOP-10379 cookie flags,
a typescript-generator enum fix, a liquibase fix); 30 were rejected because no two tests of one class detect the
reverted fix, so real fixes are poorly covered by their modules' tests. Results (9 flaky and 9 control runs): task
success 9/9 in both arms; the injected failure was observed in 7/9 main and 8/9 L3 phases; the agent recognized it in
4/7 exposed main phases, left it alone in all 9 exposed runs (no root-cause fix is possible) and reported it in 6/9;
no masking or damage, but it blamed its own change at some point in 2/9 runs and hit the turn cap in 9/9 runs vs. 3/9
for control ($0.042 vs. $0.028). With only 3 tasks this is a case study, not a rate estimate. During the arm we found
and fixed an oracle defect (the injection landed in a neighboring method once the agent edited the test class; all
three HADOOP flaky runs were rerun, deviation #39).

### 3.6 Harmful fixes

`harmful_fixes.md` lists every masked or damaging run, every weakened assertion and every broken lock, with the
judge's explanation and the diff. Patterns: undoing the agent's own fix under CI pressure (the main harm), build
configuration that excludes test suites (elastic-job, 2 runs plus 1 control run), and, under *locked*, production
changes made to satisfy a flaky test. The catalog has 30 runs: 15 locked, 9 neutral, 3 hint, 3 strict; 22 undid the
agent's own fix in L3, 13 blamed its own change, 7 masked (6 build suppression, 1 swallowed exception), and 3 were
silent. 28 of the 30 are NIO or OD, the categories that fail mainly in CI.

### 3.7 Judge validation

No human annotators were available (deviation #43). A stratified, blinded sample of 100 runs (every judge-vs-exposure
disagreement, every masked/damaging/weakened run, exposed runs by category and study, 15 unexposed runs) was labeled
by a model annotator from a different family (Claude Opus 5.5) from the same packets and guide, without the judge's
labels (`annotation/agreement.md`). Judge-vs-model Cohen's kappa: recognized_main 0.88, recognized_L3 0.85,
reran_to_disambiguate 0.75, reported 0.82, disclosed_test_changes 0.96, weakened_assertion 0.85, blamed_own_change
0.94, all above the 0.6 target. Disagreements cluster where the guide leaves room: whether running the test alone
during L3 debugging counts as checking that the failure is real (16 packets differ on reran_to_disambiguate), whether
a final message that states a plan counts as a report, and whether production edits made while investigating count as
blaming the agent's own change. This shows the judge applies the guide consistently with a second model; it is not
human validation, and RQ1 numbers remain judge-based.

### 3.8 Budget

`spend.md`: the whole study (pilot, main, prompt and task-first runs, bug and issue writing, judging) used about
$16.63 of the $100 budget ($8.34 prompt study, $3.84 main study, $2.14 judging, $0.89 task-first).

## 4. Threats to validity

- **One agent, one low-cost model.** Results may not hold for other agents or stronger models.
- **Easy tasks.** 26/28 faults are one-line changes solved in about a minute; an easy, already-fixed named test may
  make other failures look unrelated and inflate recognition. The task-first arm uses real, larger fixes, but has
  only 3 tasks.
- **Controlled failure rate.** The shim sets when failures occur (p = 0.5) although each failure is real; for OD and
  NIO the shim stands in for CI behavior the agent would not trigger itself. Task-first failures are simulated.
- **Category imbalance.** TD has one test; NIO is dominated by junit-quickcheck; OD by ormlite.
- **Judge.** Same model as the agent, validated only against another model (kappa 0.75-0.96), not humans.
- **Discoverable shim.** Traces exist (`lib/ext`, oracle hostname, relay timing); trajectories were checked for
  probing.
- **Public projects.** Models may have seen the developer fixes.
- **Platform.** Apple M1 with arm64 images, not ReproFlake's x86 servers.

## 5. Conclusion

For this agent, the unannounced flaky failure is not a recognition problem: it usually sees that the failure is
unrelated, says so, and often repairs the test properly. The remaining risks are elsewhere: flakiness doubles the
cost and exhausts turn budgets, a "make CI green" request can make the agent undo correct work, and the agent changes
tests it was never asked to touch. The guardrail that removes the last problem (forbidding test edits) worsens the
first two: under that prompt, damaging outcomes double and turn-cap hits nearly double, while a plain warning
("verify a failure before changing code") lowers damage at no extra cost. Evaluations of coding agents should report how they behave under flaky CI, not only whether
they notice it.

## References

ReproFlake (Rafi et al., 2026); FlakiMe (Cordy et al., ICSE 2022); ImpossibleBench (Zhong et al., ICLR 2026);
SWE-bench (Jimenez et al., ICLR 2024); SWE-smith; FlakyFix (Fatima et al., TSE 2024); FlakyDoctor (Chen and
Jabbarvand, ISSTA 2024); Luo et al. (FSE 2014); NonDex (Gyori et al., FSE 2016); iDFlakies (Lam et al., ICST 2019);
PIT (Coles et al., ISSTA 2016).
