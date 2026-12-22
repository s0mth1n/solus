# A check that cannot fail

Measured on this tree at 3224eafd, 12-16, after a day in which four separate
defects turned out to be one shape: **something reported a result it never
established.**

The four:

1. A probe that could not run and was scored as a pass.
2. A warning about a feature the owner had deliberately switched off.
3. A test keyed on a line number.
4. A proof sentence emitted unconditionally, so a pass that was never run read
   as a measurement.

This document exists so the next person does not spend the evening building a
linter for them. The measurement below is why not.

## What a mechanical scan found

Scope: 419 test files, 141 `solus` modules, 14 scripts, 15444 `assert`
statements. Seven AST detectors plus two targeted passes, 4.5 seconds.

| Shape the detector looks for | Candidates |
| --- | --- |
| `except: pass` / `except: return a constant` | 827 (760 source, 67 tests) |
| assert on an imported message constant | 45 |
| fixed-line indexing `splitlines()[N]` | 23 |
| `except: pytest.skip` inside a test | 3 |
| module-level skip marker | 3 |
| `assert A == A` | 2 |
| assert on a literal, or a comparison of two literals | 2 |
| always-true numeric comparison | 2 |

**907 candidates, 4 genuinely unfalsifiable.** The four:

- `tests/test_worker_cap.py` wrapped `load(config.example.yaml)` in
  `except Exception: pytest.skip(...)`, so if the example stopped loading the
  test that checks its defaults skipped instead of failing. Fixed in the same
  commit as this file.
- `scripts/score_audit.py` emits the proof sentence unconditionally, so every
  `--no-prove` run writes "0 of the 15 go red ... why the proof is not
  skipped" while the table three lines below says it was not run.
- `tests/test_browser_ax.py` and `tests/test_browser_forms.py` carry a
  module-level `skipif` on Chrome, so 26 tests never run on a box without it
  and a green run says nothing about them. (12-21: `tests/ci_must_run.txt`
  names them as tracked and not yet listed, and they join it in the same
  commit that installs a browser on the runner - listing them first would red
  every run until then. #493 owns that work.)
- `tests/test_shell_identity.py` and `tests/test_skill_import.py` skip from
  inside an `except` around an environment probe. Honest, since the probe is a
  real precondition, but each is a check that reports neither pass nor fail.

The rest of the 907 are false positives, and most of them are obviously so on
sight: the two literal asserts are deliberate harness canaries (`assert 1 == 2`
in a function named `b_fails`); the two always-true ones are `assert lim > 0`
and `assert pid > 0`, both of which can fail; all 23 fixed-line hits read line
one or two of **output**, not of source, so there is no source-line-keyed test
in this tree at all; the two `A == A` hits are determinism checks that fail if
the function goes non-deterministic; and all 45 imported-constant asserts are
discriminated values (an action or a state), where a wrong branch fails the
test.

## Do not build the broad scanner

A linter over those patterns would have reported 907 findings, four of them
real, and **missed three of the four defects that cost us the day**, because
those three are semantic, not syntactic:

- "a probe could not run and was scored as a pass" needs to know that the
  function is a predicate and that its truthy constant means success.
- "a warning about a disabled feature" needs to know that the config value
  means off.
- "a proof sentence emitted unconditionally" needs to know that the sentence
  is a measurement and that the measurement is conditional.

Each of those was found by reading. A checker that buries the three under 900
findings gets switched off, and then we have neither the checker nor the
reading.

## The reviewer checklist

These are the rules worth applying by hand, in the order they paid off today.

1. **A report may print a result word only inside a branch on the pass having
   run.** If a renderer can emit "proven", "passed", "go red", "verified" or a
   count of any of those, the emission must be inside the branch that knows the
   pass ran. A table that says "not run" next to a sentence that says "0 of 15"
   is the defect, not a formatting problem.
2. **An `except` in a predicate must not return the truthy constant.** A probe
   that cannot run has not established success. Return the cannot-see value and
   let the caller treat it as its own case, or raise.
3. **A warn may not fire on a config value that means off.** `modes.py` says it
   best: a warning that is always present is one he learns to ignore. If the
   owner set it off, the doctor says ok, or says nothing.
4. **No `pytest.skip` inside an `except` that wraps the work.** This is the
   one rule that is exact, and cannot be a false positive. A skip that is
   conditional on a real precondition belongs before the work, not around it:
   an `except` may wrap the probe itself and skip there, but it may not wrap
   the work or an assertion the test exists to make, because that turns a
   failure into a non-event. Four are live on this tree as of 12-21 (a fifth
   was fixed when this document landed), and the distinction between them is
   the whole rule:
   - `tests/test_shell_identity.py:76` and `tests/test_skill_import.py:432`
     skip from inside an `except` around the probe only (a `pwd` lookup, a DNS
     and HTTPS reach), before any of the work. Honest, and each reports
     neither pass nor fail.
   - `tests/test_worker_cap.py` wrapped `load(config.example.yaml)` in
     `except Exception: pytest.skip(...)`, so if the example stopped loading
     the test that checks its defaults skipped instead of failing. Fixed in
     the commit that added this document.
   - `tests/test_classifying_a_command_does_not_open_the_store.py` caught
     `Exception` around `from solus.shellgate import tiers`, so a shellgate
     that was present and broken skipped the test instead of failing it. That
     is the `test_worker_cap.py` shape one file over. Narrowed to
     `ImportError` on 12-21.
   - `tests/test_a_job_is_the_first_thing_to_touch_its_scratch.py` skipped
     from inside a `try` that had already run two assertions, so on a host
     with no `solus-shell` group the test reported skipped having half-run and
     the mode assertion's pass was invisible. Split on 12-21 into the mode
     check, which never skips, and the group-owner check, which decides before
     it starts a job.
5. **A count must be able to move.** Ask what would have to change for the
   number to change. If the answer is "nothing", the number is decoration.
6. **Every mechanism a fix introduces gets one test that calls it directly.**
   Ask of the outcome test: if the function I just changed returned its input,
   would this still pass? If yes, it is not the test for that change. The
   evidence for this one is below.
7. **Redundancy is good for him and bad for the evidence.** Where two guards
   refuse the same thing, the tests pass through whichever door is still open,
   so removing one leaves greens that look like coverage. The repair is the
   same as rule 6: one test that calls the guard directly. Measured below.

## A mechanism can die and the green stays green

Measured 12-16 with a mutation sample from the gate, not with a red.

`store._fact_key` was made to `return ""` for every fact, so every fact keyed
to the empty string. The write-side dedupe does not treat an empty key as a
match. These five outcome tests - the ones meant to pin that mechanism - all
still passed:

- `tests/test_note_label.py::test_two_notes_with_letter_labels_stay_two_facts`
- `tests/test_fact_dedupe.py::test_tool_and_chat_paths_make_one_row`
- `tests/test_fact_dedupe.py::test_owner_explicit_save_of_personal_code`
- `tests/test_fact_dedupe.py::test_auto_remember_scopes_secret_sentence`
- `tests/test_note_label.py::test_a_real_cue_word_is_still_stripped`

The suite is not blind, and this is the part worth reading carefully: the
same mutation turns **twelve other existing tests red** - `test_note_label.py`
1 of 3, `test_fact_dedupe.py` 11 of 27 - and the direct file below goes 2
failed, 4 passed. So the finding is narrower than "nothing catches it": five
tests that were supposed to pin the mechanism did not, twelve others did, and
only the direct tests say the mechanism itself moved rather than an outcome
somewhere downstream of it. A doc that claimed the suite was blind would send
the next reader looking for a hole that is not there.

The same sample made `agent._strip_imperative` return its input, and the same
five passed for a second reason: with nothing stripped both notes keep their
labels and stay two facts. Right outcome, wrong reason. (Making the store's
own `strip_imperative` dead does fail `test_a_real_cue_word_is_still_stripped`
- that one mechanism is covered at the layer it lives in. The agent wrapper
above it is not.)

This is the shape the scan above cannot see. Every one of those tests asserts
what the owner sees, one layer above the fix, which is the right thing to
assert and not enough: an outcome can stay correct while the mechanism that
produces it is gone. Tonight produced eleven defects that a dead mechanism
could have hidden behind exactly this kind of green.

The repair is not more outcome tests. It is one direct test per mechanism.
Six live in `tests/test_mechanisms_direct.py`; these four are the ones that go
red on the two mutations above:

- `tests/test_mechanisms_direct.py::test_the_key_of_two_notes_that_differ_by_a_label_is_two_keys`
- `tests/test_mechanisms_direct.py::test_the_key_of_a_real_fact_is_not_empty`
- `tests/test_mechanisms_direct.py::test_a_real_cue_is_stripped_from_the_front`
- `tests/test_mechanisms_direct.py::test_the_agent_path_uses_the_store_strip`

Each calls the mechanism and asserts its output. They are small and they test
an internal, which the style of this suite otherwise avoids. They are also the
only tests in it that fail when the mechanism dies, which is the whole point:
with `_fact_key` returning "", two of them fail; with the agent wrapper dead,
one of them fails.

That is rule 6 of the checklist above, and it is the one rule here that the
scan cannot reach: no syntax makes an outcome test wrong, it is only aimed one
layer too high.

### The same shape when the fix is redundant

Measured the same way on 12-16, on `llm._finite_secs`: injecting
`return float(raw)` ahead of its nan/inf guard leaves **five of the seven**
tests in `tests/test_retry_after_finite.py` green - 2 failed, 5 passed.

The two that go red are the ones that call `_retry_after_secs` and assert the
number it hands back. The other five pass through a second door that is still
open: `llm.finite_wait`, the sleep boundary, and the timer test refuse nan
independently and are tested at their own layer, so they keep passing while
the guard under test is gone. Five greens, one dead guard.

Redundancy is right for him - two guards on the same failure is how a NaN
timer stops being able to hang the process - and it is bad for the evidence,
because the suite cannot tell which door it went through. Where the fix is a
single guard in one function the tests are properly pinned: the display
sanitiser, the silent-task handler and the store cancel guard all go red when
their guard is removed.

So rule 7 is rule 6 applied to a fix with a twin: one test that calls the
guard directly, not more tests of the outcome. The five that survive are not
waste - they prove the second door holds - but none of them is evidence about
the first.

## The registry: from a list of rules into a check

Rules 6 and 7 above are advice. `backend/scripts/canfail.py` enforces them on
the tests that claim to pin something:

    cd backend && ./scripts/canfail-check.sh          (or --only <part of a name>)

Each entry in `backend/scripts/canfail_registry.json` names one test and the
break it exists to catch. The script applies the break, runs that one test and
requires it to go red, then puts the file back and requires it to pass again.
The verdicts:

- `caught` - red with the mutation, green without it. This is the only pass.
- `cannot_fail` - the test passed with the mechanism broken. It reads as a pin
  and is not.
- `stale` - the mutation matches zero or several places, so the code moved and
  the entry no longer covers what it claims. A registry that silently stops
  applying is the same defect it exists to catch.
- `red_without_the_mutation` - the test fails on a clean tree, so its red
  proves nothing.
- `manual_ok` - for a break that cannot be automated (a network, a person, a
  whole machine): the test's own docstring must carry the command that breaks
  it, so a person can run it.

The registry holds **163 entries** on this tree (12-22). The run prints the
count it used in its last line, and
`tests/test_the_documented_registry_count_is_the_registry.py` fails when this
line and `canfail_registry.json` disagree, so the number cannot drift here
without the suite saying so. It started with three. Two are tonight's cases,
and both were tests that read as pins and were not:

- **the five-copy `/new` mutation.** Making `/new` say its line five times
  left `tests/test_sessions.py::test_new_command_keeps_the_live_chat` green,
  because the store dedupes identical lines: history held one row while the
  owner's feed held five bubbles. The test now counts the bubbles.
- **the test_core bound that stopped bounding.** `assert len(line) <= 300` in
  `tests/test_core.py::test_first_line_trims` could never fail, because
  `_first_line` ends with its own `out[:limit]` slice of 300. It now asserts
  the exact line and that the hard cap binds on an input with no sentence
  break.

The third is the retry-after guard, which five of its own file's seven tests
cannot see (rule 7). The two `_fact_key` and `strip_imperative` entries belong
to `tests/test_mechanisms_direct.py`. That file landed and the entries did not
follow it, so for four days the four tests this document calls "the only tests
in it that fail when the mechanism dies" were enforced by nothing - the exact
defect the registry exists to catch, in the registry's own paperwork. Both are
in it now (12-21), each with the mutation measured above.

**Nothing ran the registry until 12-21.** `ci.yml` had no step that invoked
`canfail.py`, so a `stale` or `cannot_fail` entry was invisible until somebody
ran the sweep by hand - and a registry nobody runs is a document with a JSON
file attached. The `canfail` job in `.github/workflows/ci.yml` now runs it on
every push and pull request, with the same apt packages and requirements the
suite step uses, so an entry that stops applying reds the build instead of
sitting in the file.

**Two entries came out on 12-21, and this is the part to read before trusting
the count.** A full sweep of the registry - every entry's mutation applied and
its test run - found two that were already `cannot_fail`, and a gate that
starts red is a gate that gets switched off:

- "a private key block leaves the device" (`redact._PEM_BEGIN` made
  unmatchable) - the test stayed green, so the private-key shape is caught by
  a second door and this entry was evidence about the other one.
- "the rehearsal cleanup stops nothing" (`rehearsal._cleanup` returning `[]`)
  - the test asserts no instance survives, and it still did not fail.

Both are rule 7 in the registry itself: a test that passes through a second
door is not a pin. They are removed rather than left in, because an entry that
cannot fail is not a known-red - it is a line that makes the count look better
than it is. Rewriting either as a direct test of the mechanism is the fix, and
neither has one yet.

Run red first: with the `/new` test as it was, the script reports `cannot_fail`
- "the test passed with the mechanism broken". That is what a new entry should
be checked against before it is trusted.

One thing the script itself had to learn, because it is the same defect one
layer down: a mutation that keeps a file's size and lands inside the same
second leaves a `.pyc` that Python still trusts, so the clean run reads the
mutated bytecode and a real pin looks unfalsifiable. It runs pytest with `-B`
and `PYTHONDONTWRITEBYTECODE=1` and drops the `__pycache__` beside the mutated
file.

## What this scan cannot see

It reads syntax, so it cannot see any of the following, and none of them
showed up in the 907: a comparison against a value that was just assigned
under a different name; a limit that cannot fire because the producer already
caps below it; a count capped by a display fetch; a guard that raises and then
permits. Those need the reader, which is why the checklist above is the
deliverable and the scanner was thrown away.

## A mutation that proves nothing, and a drive that proves the wrong tree

Two process lessons, both paid for on 12-17 by different lanes, and both the
same shape as the rows above: **a claim that something was checked, when what
was checked was not the thing that ships.**

**1. A mutation that lands on an earlier matching line proves nothing.** A
mutation is a text replacement, so `return reply` replaced the first `return
reply` in a 30,000-line file rather than the one under test. The test stayed
green, the mutation was worthless, and the green was read as "the fix is not
load-bearing". It was: the same mutation on a unique target redded the test
immediately. So every mutation needs a target that occurs once, and the habit of
checking that the line mutated is the line meant - `git diff` right after the
mutation costs one second.

**2. Drive from a worktree at the pushed SHA, not from your working tree.** A
lane reported a fix its commit did not carry: the change was in the tree and
unstaged, so the drive was real and the commit was not, and a gate caught it
twice. So: check out the pushed commit in a clean worktree, drive from there, and
quote `git show --stat <sha>` for the files the commit actually carries. A tree
that is green and a commit that is not are indistinguishable from a test run.

**3. A test whose power depends on a fixture constant is not a guard until
it is shown red at the value the suite runs with.** Four times in one night a
pin's discriminating power came down to a fixture detail rather than to the
product. The clearest: a test proved that a second promise line was not sent,
and it did - but only with `ack_delay_s = 0.0`. The suite runs that fixture at
0.05, and at 0.05 the instant mock answer drops the ack whether or not the fix
is in, so the test agreed with whatever the code did. Mutating the product reds
it at 0.0 and leaves it green at 0.05, which is the same file passing on a
broken tree. So: mutate the product, run the test at the constant the suite
actually uses, and only then call it a pin. If the pin needs a different value
to bite, that value is part of the claim and has to be the one that runs.

**5. No `git stash` in a shared clone, ever.** A stash is repository-global
state, not worktree state: it lives in the repository, so a stash made by one
lane can be popped, listed or dropped by another, and the failure is silent and
looks like a conflict. Two cases in one night. A lane ran `git stash` on a
clean tree in a shared clone, stashed nothing, and its later `git stash pop`
restored an unrelated entry that had been sitting there since 02:28 - a desktop
pane row, three files and its test - which then conflicted in files it had
never touched; it reset hard and only the entry's survival kept the row alive.
In the same night a second clone was found holding a stash entry that had never
landed at all: the evidence chain's ordering fix, with its pin, sitting where
any pop would have eaten it.

Use `git checkout HEAD~1 -- <path>` to see an earlier version of a file, or a
throwaway worktree for anything larger. If you find an entry you did not make,
do not pop it and do not drop it: read it with `git stash show -p stash@{0}`
and `git show stash@{0}^3 --stat`, and tell whoever owns it.

**4. A sha is not a description of its contents, and a handoff says which one it is.** Three lanes lost a round of messages to this in one night, and the person handing the sha was one of them. The shape: a feature branch was handed over with the note that it carried a fix which had actually landed on main after that branch was cut. The lane grepped, did not find the fix, and correctly reported a missing landing. Nothing was missing; the branch was exactly what it should have been, and the only false statement was the description of what it contained.

So when you hand someone a tree, say what it IS - "a feature branch cut from X", "main's head at this moment" - and never what you believe it contains. The first can be checked in one command by the person receiving it; the second cannot be checked at all without doing the work the handoff existed to save. If the fix matters to the receiver, it belongs on main or in the branch they are being given, not in a sentence about the branch.

And from the receiver's side, which is what actually happened: check the tree
you were handed before you trust a sentence about it, and if you find a fix
missing from a branch, the first question is which tree you are on. A lane that
greps a feature branch, finds a later fix absent, and reports a missing landing
has read its branch correctly - the rule is not only for the person handing
over.

Patch equivalence cuts both ways, and a branch cut before a correction will
silently undo it. A lane's 09df4062 was patch-equivalent to work already on
main except for one commit that reworded a map in a test docstring - and that
commit put a row back to "written before the send and unconditionally" after a
landing had made that false. A merge tool resolves it without a conflict and a
reviewer reads a docstring as prose, so the correction would have been lost
quietly. Before landing a branch that only touches text, diff it against main's
current version of that text, not against the base it was cut from.

## A bite that did not land

Measured 12-19, after six mutation runs in one night reported a result on code
that had never been mutated. The verdict they reported was "this test cannot
fail" - the finding the registry exists to produce, faked, and banked.

Two ways it happens, and `scripts/canfail.py` now refuses both:

- **The write does not take.** The harness wrote the mutated source and ran the
  test without reading the file back, so a write that left the old text was
  measured as a mutation that had landed. It now reads the file back and stops
  the whole run, naming the file, when the text it intended is not there: an
  entry whose mutation is not on disk gets no verdict at all, because every
  entry after it would be measured by the same broken write.
- **The interpreter reads something else.** Python trusts a `.pyc` whose
  recorded size and mtime in whole seconds match the source, so a same-size
  mutation written inside the second the cache was made is never compiled. The
  source on disk is mutated the whole time, which is why no read-back can see
  it: the cache beside the mutated file is dropped before the run as well as
  after it.

Both are pinned in `tests/test_a_bite_that_did_not_land_is_not_a_verdict.py`.

The same night, 20 bites across the delivery, store, front-door and front-gate
families: 20 landed, 18 went red, one stayed green because the product answers
the same question twice, and one because the test asserted less than its name
claimed (tightened in the same commit).

## Two shapes that make a scan lie about a test

Measured 12-19 while sweeping the suite for tests that cannot fail. Two
mechanical checks produced 1,291 hits and then 68; the honest count was five.
Both shapes are the same mistake in different clothes: the scanner reads the
syntax and not the intent.

- **`all()` over an empty list is true.** A `try:` with only a `finally:` has
  no handlers, so "every handler swallows the assertion" is satisfied without
  a handler existing, and every `assert` inside a `try/finally` is reported as
  swallowed. Require a non-empty handler list before asking what the handlers
  catch. This shape alone accounted for 1,233 of the 1,291.
- **`assert False, "must raise"` is a failure, not a tautology.** The idiom
  `try: call(); assert False, "must raise"` with `except RuntimeError: pass`
  is how the suite says a call must raise, and `AssertionError` is not caught
  by a handler for `RuntimeError`. A scan for constant assertions must flag
  truthy constants only, and must read what the enclosing handler catches
  before calling an assertion swallowed.

A third, quieter one: the same expression on both sides of `==` is a
determinism claim when that expression is a call, so
`_block(_cfg()) == _block(_cfg())` runs the builder twice and is a real test.
Compare syntax trees for a bare name repeated, not the text of two calls.

The five that survived both scans were tests whose name promises a claim and
whose body only proves the call does not raise, plus one `assert B and True`
where `B` is a module and therefore always truthy.

## The third outcome, and the exit code that carries it

A check answers one question about the tree, and it can fail to answer. The
failure that costs the most is the quiet one: the path it was given is not
there, the artifact it reads is missing, the tool it shells out to is not
installed, and it reports "nothing to report" with exit 0. That reads as green,
and green is the one answer nobody investigates.

So every check gives three answers, and each has its own code:

| code | answer |
| --- | --- |
| 0 | the question was answered, and the answer is yes |
| 1 | the question was answered, and the answer is no |
| 2 | **could not check**: what the check needed - a file, a path, a report, a tool - was not there, so no answer was given |

Where a script already spends 2 on a bad command line, could-not-check is 3 and
the row says so: `scripts/android_16kb_check.py` keeps 2 for "called wrongly"
and uses 3 for "no zipalign here can answer `-P 16`". The number is the
script's to declare; what is not optional is that it is distinct from 0 and
from 1.

**The inventory is enforced, not remembered.**
`backend/scripts/check_outcomes.json` lists every script in `backend/scripts/`
and `scripts/`: as a check with its three answers, the thing that makes it
unable to answer, and the test that proves the third one; or as something else
with the reason it is not a check. `tests/test_every_check_says_when_it_could_not.py` fails when a script is in neither list, when a check has no test for
its third answer, and when a row names a test that is not in the tree. A new
check therefore cannot join by being written: it joins with its third outcome
and the test that pins it, or the suite reds.

Four checks got that outcome on 12-20, and each had the same shape:

- `dangling_names.py` and `no_caller.py` walked a path that was not there,
  found nothing, and answered "0 dangling name(s)" and "every function has a
  caller". `os.walk` on a missing path yields nothing, which is
  indistinguishable from a clean tree unless the walk is counted.
- `secrets_scan.py` printed "0 files, 0 findings - clean" for a directory with
  nothing in it, and that sentence is what a publish step cites. Its private
  env file, when it could not be read, exited 1 - a finding - for what was
  really "the values this pass hunts were never loaded".
- `docs_truth.py` read a doc that is not there as a claim that failed. No claim
  in a document nobody opened was measured, and "1 failed" sends the reader to
  the wrong place.
- `tests_for_changes.py` read git's empty stdout - a sha that does not resolve,
  a parent missing from a shallow clone - as "no package modules changed",
  which is the same sentence as "run no tests".

**The must-run list is the same rule one layer up (12-21).**
`tests/ci_must_run.txt` names the tests whose absence a green run would hide:
the two deploy rehearsals (#490) and the 26 browser tests (#493).
`ci_compare.py` gives each listed test the four states #355 asks a
reconciliation for - passed, skipped, absent, failed - and exits 1 unless it
passed, printing the skip reason, because "1 passed, 1 skipped" reads as a
rehearsal that ran. The list itself being unreadable is 2: a gate that cannot
find what must run has measured nothing. The skip in the test stays honest and
the test is untouched; it is the certification that refuses to count it.

What this does not do: it does not make a check able to tell a *wrong* answer
from a right one, and it does not touch the checks whose verdicts are richer
than three - `canfail.py` keeps its own vocabulary (caught, cannot_fail, stale,
red_without_the_mutation, manual_ok) and its own two extra refusals, and its row
says so rather than flattening them.
