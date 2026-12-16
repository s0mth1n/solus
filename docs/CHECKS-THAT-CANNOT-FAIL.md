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
  and a green run says nothing about them.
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
4. **No `pytest.skip` inside an `except` in a test.** This is the one rule that
   is exact, has a live instance, and cannot be a false positive. A skip that
   is conditional on a real precondition belongs before the work, not around
   it. A skip around the work turns a failure into a non-event.
5. **A count must be able to move.** Ask what would have to change for the
   number to change. If the answer is "nothing", the number is decoration.

## What this scan cannot see

It reads syntax, so it cannot see any of the following, and none of them
showed up in the 907: a comparison against a value that was just assigned
under a different name; a limit that cannot fire because the producer already
caps below it; a count capped by a display fetch; a guard that raises and then
permits. Those need the reader, which is why the checklist above is the
deliverable and the scanner was thrown away.
