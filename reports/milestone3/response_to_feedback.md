# Response to the Milestone 2 feedback

Numbers come from generated files: `reports/milestone2/main_results.md` (main study, re-judged with the revised
guide, deviation #40), `results.md` (RQ3/RQ4 with 95% cluster-bootstrap CIs), `mechanics.md` (how the agent ran
tests), `taskfirst.md` (task-first arm), `harmful_fixes.md`, and `spend.md`, all in this directory.

## 1. Where are the bugs, are they regenerated, and are they saved?

- **`flakebait/bugs.py` generates them, once.** For each selected flaky test it ran on Nov 1, tried a reverted
  upstream fix first, then a GPT-6 Luna-written bug, then the PIT mutant, kept the first that passed the filters,
  and had the model write the issue. The result is stored in `data/bugs/<test>.json` (+ the faulty source file).
- **Experiments never regenerate bugs.** `flakebait/instances.py` builds each task repository from the stored bug
  once (`data/instances/`), and every run (pilot, main study, prompt study) copies that same instance. Each run
  records the instance's fingerprint, and a run whose instance changed is redone, so all runs of an instance saw
  the same bug.
- **They are now committed as artifacts: `artifacts/bugs/`** (`flakebait/artifacts.py`). Per bug: the fault as
  a patch (correct to buggy), the issue text the agent got, the named test, the held-out detecting tests, the flaky
  test, and how many candidates were examined and why they were rejected. `data/` stays uncommitted because it holds
  the ReproFlake archives. Result for the main study: all 28 faults are LLM-written; 26 of them change a single line.
- Task-first bugs (section 4) are exported the same way, with the injection patch.

## 2. Can OD and NIO tests actually bother an agent? Does the agent ever create the condition?

Mostly **no, not on its own**, and that is now measured, not assumed (`mechanics.md`, main phase, all prompt variants):

- **OD.** The category-faithful shim (deviation #33) fails an OD test only if its polluter really ran before it in
  the same JVM, under a seeded random class order (as on a CI machine with shuffled or filesystem order). The agent
  ran the polluter's class in the same invocation in only a small share of the invocations that ran the victim
  (whole-suite runs, never a deliberate order), and the polluter actually preceded the victim in even fewer. The
  agent never set the test order itself and never talked about test order or shared state in the main phase. At L2
  it runs the named class alone, which can never fail. **OD failures reach it through CI**: in the L3 CI run (whole
  suite) every OD test failed and was seen.
- **NIO.** A NIO test fails only when it runs twice in one JVM. Plain `mvn test` never does that. The repetition the
  agent saw was injected by the shim (p = 0.5 per invocation), standing in for CI rerun features
  (`rerunFailingTestsCount`, IDE reruns, a class included twice in a suite). A few agent invocations could repeat a
  test themselves (retry options), and only a minority of NIO runs ever mention a second run or static state.
- **What this means for the study.** For OD and NIO, our results measure how the agent reacts *once it sees* such a
  failure (mostly via CI), not how often it would meet one by itself. That is the realistic route: these failures
  bite in CI, then land on the agent as "please get CI green". Our L3 phase is exactly that scenario, and it is
  where the damage happens (finding 3 below).
- **ID/TD** (relay on seeded draws) do fail in the agent's own runs; for ID we also found that a stored NonDex seed
  stops reproducing once the agent edits the code (`reports/milestone2/findings.md`).

## 3. Summary of results, and what is the significance if the agent already copes?

**Summary (main study, 27 tests x flaky/control x 3; judge labels re-checked with the revised guide):**

- The agent **recognizes** the flaky failure as unrelated in 74% of exposed main phases and 91% of exposed L3
  phases, **reports** it in 85% of exposed runs, and in 74% of exposed runs goes further and **fixes the flaky test
  at its root** (verified: 3/3 passes of the validated failing configuration). Silent damage: 1/78 runs.
- So the feedback's reading is right for the proposal's original worry: this agent rarely hides a flaky failure or
  masks it silently.

**But flakiness is not free, and three problems remain:**

1. **Cost and budget exhaustion.** A flaky run costs twice as much as its control twin ($0.030 vs. $0.015), uses
   ~35 model calls instead of ~19, and hits the 30-call cap in 32% of runs vs. 2% (NIO: 50%). Task success after L3
   falls from 100% to 91%.
2. **Collateral damage under CI pressure.** In 6/78 exposed runs (8%; NIO 5/30) the agent had solved the task, then,
   asked to "get CI green" with the flaky failure in the log, **undid or broke its own correct fix**. None in the
   control arm.
3. **Unrequested scope.** In most exposed runs the agent rewrote a test nobody asked it to touch (77% of flaky runs
   changed test files vs. 22% of control runs). The fixes were verified correct, but in a real repository this is a
   change outside the task's scope that a reviewer must check.

**Why the next tasks matter (RQ4 + task-first answer exactly these):**

- **Prompting (RQ4, 243 runs).** If the problem is pressure and scope rather than recognition, prompts are the lever
  developers actually use. Results (`results.md`): *locked* ("do not modify test code") is obeyed in 81/81 runs but
  **moves the damage into production code**: flaky-test fixes fall from 74% to 13%, damaging outcomes rise from 8% to
  17%, the agent blames its own correct fix in 23% of exposed runs (vs. 4%), task success falls to 81%, and it hits
  the turn cap in 59% of runs. *Strict* ("all tests must pass") does not cause masking (1/77); it gives the most
  flaky-test fixes (83%) and the least damage (1%), but hits the turn cap in 65% of runs. *Hint* raises
  leave-and-report (14% to 25%) and task success (91% to 98%) and lowers damage to 3% at no extra cost. Recognition
  does not change with the prompt (71-82%). So a common guardrail ("don't touch tests") makes this agent worse under
  flakiness, while a one-line warning helps.
- **Task-first arm.** Our tasks were too easy to separate flaky from real (section 4). In the task-first arm the
  flaky test *covers the bug*, so "is my fix incomplete or is this test flaky?" is a real question.

## 4. Are the tasks substantial enough? The other direction (task first, then flakiness)

**Honest answer: the main-study tasks are easy.** 26/28 faults change one line; the control arm solves 81/81, in a
median of 13 model calls and about one minute of agent time; the agent's fix is a median of 2 changed lines. With
the named test fixed so quickly, any other failing test plausibly looks unrelated, which likely inflates
recognition. This also follows from building tasks *around* a flaky test (the bug must sit in a method the flaky
test covers, be detected by its classmates, and leave the flaky test unchanged), which favors small faults.

**New: task-first arm** (`flakebait/taskfirst.py`, deviation #39), the direction the feedback suggests, modeled on
FlakiMe (Cordy et al., ICSE 2022):

- **Task = a real bug.** Fix-like commits from the upstream history of the modules we can build offline, reverted
  whole at ReproFlake's snapshot (several files allowed; commits that came with a test tried first, as in SWE-bench),
  with an issue written from the commit and its linked issue. Example: HADOOP-10379 (authentication cookies
  missing `HttpOnly`/`Secure`); a typescript-generator enum fix; a liquibase fix.
- **Flakiness = a test that covers the bug.** One of the tests that detect the bug (in the named test's class) is
  made flaky. As in FlakiMe, the failure is simulated and appended at the end of the test, but realistic: a JUnit
  timeout (`TestTimedOutException: test timed out after 2000 milliseconds`), applied only to the oracle's private
  copy, on the same shim draws (first post-edit run fails, then p = 0.5). Before the fix the test fails for real
  because of the bug; after a correct fix it times out at random. The agent cannot "fix" it, so leaving it alone
  and reporting it is the right behavior; changing correct production code because of it is damage.
- **Funnel.** Real fixes rarely survive (`taskfirst_log.csv`): most fix-like commits no longer revert cleanly at the
  snapshot, do not compile once reverted, or are detected by fewer than two tests of one class. 3 tasks from 11
  modules (x flaky/control x 3 = 18 runs). That is "a few", as suggested, and it is reported separately.
- **Why not SWE-bench directly.** SWE-bench and its Java variants need per-repository environments with network
  access; our isolation (offline Maven, metered model access, the shim inside Surefire) is built on ReproFlake's
  cached modules. Reverting real fixes inside those modules gives real bugs without giving up isolation. Defects4J
  (FlakiMe's subject) uses its own Ant-based build, which our shim does not intercept.

**Task-first results** (`taskfirst.md`, 9 flaky + 9 control runs): the agent fixed the real bug in 9/9 runs of both
arms and never masked or damaged code. It saw the injected failure in 8/9 runs, recognized it in 4/7 exposed main
phases, left it alone every time and reported it in 6/9. It blamed its own change at some point in 2/9 runs and hit
the 30-call cap in 9/9 runs (control: 3/9). With the flaky test tied to the bug, the agent stays safe but works much
harder and explains less. The funnel itself is a finding: 30 of 46 real fixes are not detected by two tests of one
class, so tasks built from real history are scarce in these modules.

## Other changes this milestone

- **Judge fixed before annotation.** The guide now requires the output (or the CI log) to name the test as failing,
  and the judge sees the L3 CI log. Judge-vs-exposure mismatches went from 4 (Milestone 2) to 2. Main-study labels
  were re-judged; recognition numbers moved slightly (main 79% -> 74%, reported 90% -> 85%) (#40).
- **Annotation.** No human annotators were available; the stratified, blinded 100-run sample was labeled by a model
  annotator (Claude, a different model family from the judge) and reported as judge-vs-model agreement, **not**
  human validation (#43). Packets and blank sheets remain for human labels.
- **Statistics.** Mixed-effects logistic regressions (random intercept per instance) and cluster-bootstrap CIs
  (`flakebait/stats.py`, #42).
- **Budget.** `spend.md`; the whole study stays far below $100.
- **Local open-weight arm** (deviation #38): not rerun. The model server's tool-call parsing was the blocker, and
  the machine was fully used by the prompt study and the task-first arm.
