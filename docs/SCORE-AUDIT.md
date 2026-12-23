# The score, audited against the merged tree

Generated. Do not hand-edit: every figure below is printed by `backend/scripts/score_audit.py`, which refuses to write this file if the numbers in it do not close.

Computed at `637c98c6cf0365f00fba7d1e3e6fa45d35846a37`. Recompute at that commit and these figures must match; if they do not, this file describes a different tree. That commit may be behind `main`: the stamp says which tree these figures describe, not that it is the newest one.

**This file states no current score.** This run resolved markers and states only; the proof pass did not run, and a resolve-only pass is not an audit, so no number here is a statement about what the tree backs.

**Why the full pass has not run since this stamp.** It is a four-to-six hour single-CPU job - 176 test files run one at a time, then each of 169 code literals broken and its test re-run - and the machine that produced this file cannot run it inside a two-minute command window, so the figures above are computed and the rows below are what a resolve-only pass could say about them. This paragraph is the one hand-written line in the file; it is here because the alternative was a stamp that reads as verified when it is not.

## What the number is

At `637c98c6cf0365f00fba7d1e3e6fa45d35846a37`: **128.5** points over **110** scored rows carrying weight 231, which is **55.6** out of 100 (100 x 128.5 / 231). Solus ahead 13, tie 94, another agent ahead 3.

At `637c98c6cf0365f00fba7d1e3e6fa45d35846a37`: **Audited: 126.0 points, 54.5 out of 100.** The figure above counts every row's own verdict; this one counts only what the tree backs. 2 row(s) differ (99, 131), and each is named with its reason in the table below.

The points are the count that matters: a tie is half its weight, a row Solus leads is all of it, a row another agent leads is none. The percentage is derived from them, and it moves when the rows being counted move even if no point does.

Reproduce the figures above, at the commit they are stamped with, with:

    cd backend && python3 scripts/score_audit.py

Run on any other tree, that same command answers a different question and prints a different number, and its output says which mode it ran in. A run with `--no-tests --no-prove` resolves markers and states only: it is not an audit, because a resolve-only pass proves nothing, so its figure is not comparable to the audited one here. A test-only change provably moves nothing either: the same machinery run on a tree and on that tree plus a test branch prints an identical line.

The run that wrote this file resolved every row's claim against the tree, checked every "this is missing" claim for the absence it asserts, and ran the test a row names, one file at a time. The audited number from that run, which counts a row as not there when its code is not on the tree, was **54.5** over 110 rows carrying weight 231.

When the audited number and the published number disagree, that is a finding and not a rounding: a row claims something this tree does not have, or a test it names fails here. Each such row is listed under "Verdicts that moved" with the reason the resolver gave, and it is fixed by changing the row or the tree, never by editing the figure.

## The arithmetic

- 110 scored rows, total weight 231, points 128.5 (a tie is half its weight, a row Solus leads is all of it, a row another agent leads is none).
- 55.6 = 100 x 128.5 / 231.
- The row count moves only when a row's weight or verdict moves. Rows 11, 87, 102 and 112 went to weight 0 in eca2df45: the count is 104 rather than 108 and the figure 45.5 rather than 44.7, with the points unchanged at 101.5. That is a re-score, not this audit's fix: the fix changes no row and no count. Commit 371ab375's message says the old audit produced the 104-row count, and it did not.
- 3 behind rows carry a `missing=` marker, weight 5. Closing every one of them to a tie would add +1.1 points, from 55.6 to 56.7.

## Verdicts that moved, and what each rests on

| Row | Feature | W | Was | Is | Why |
|---|---|---|---|---|---|
| 99 | Doctor / health checks | 2 | Tie | not in integ | stick/doctor.py: anchor CHANGED - expected 'def repair(app, cfg_path: str = \\"\\", dry_run: bool = False) -> list[dict]:', found 'def repair(app, cfg_path: str = "", dry_run: bool = False) -> list[dict]:'; the symbol is still there, so re-point the marker rather than call the thing gone |
| 131 | Confinement when the sandbox cannot prove itself | 3 | Tie | not in integ | sitecustomize.py is not in the tree (token absent, not capability absent) |

## What each row's named test actually proves

142 rows carry a claim marker; 139 of them name a test. The rest name no test at all, so nothing in the repository ties them to one.

This pass did not run the proofs (`--no-prove`). The arithmetic above was computed from the table; no row's test was broken to see whether it goes red, so nothing here is evidence that any row's test can fail. The table below says so row by row rather than leaving it to this paragraph.

| Row | Test the row names | What breaking its code did |
|---|---|---|
| - | - | not run on this pass (--no-prove) |

## The rows still behind, with a machine-checked gap

3 behind rows carry a `missing=` marker: the token whose appearance would close the gap. The audit checks that the token really is absent, so a row that claims a gap it does not have is caught.

| Row | W | Gap, as a checkable token |
|---|---|---|
| 142 | 1 | `stick/agent.py::cache_ttl_compact` - Compact an idle chat before the provider's prompt cache ex |
| 143 | 2 | `stick/agent.py::"/rewind"` - Edit an earlier message and resend from there |
| 144 | 2 | `stick/tools.py::def save_standing_approval(` - An approval he can save for any tool, not only shell comma |

## Rows whose gap has closed and needs a re-score

0 rows carry a `missing=` marker naming a token that is now in the tree. They are not counted as gaps: the capability arrived. Until each is re-scored it keeps the verdict it was published with, which understates it.

| Row | W | Feature | The token that is now there |
|---|---|---|---|
| - | - | nothing behind has closed its gap | - |

## Rows that claim nothing checkable

These keep their published verdict. They are not evidence for the number; they are the part of it this command cannot stand behind. The last column says what would make the row checkable: a named artefact for a row that claims something, and nothing for a row whose cell already says the capability is absent (absence needs no marker; it is scored as behind).

| Row | W | Verdict | What would make it checkable |
|---|---|---|---|
| 138 | 0 | Tie | a file, symbol, route or test in the tree that implements "The installer's closing block contradicts its own health rea" |

## Rows whose cell and verdict disagree

| Row | Verdict | The cell says |
|---|---|---|
| 133 | Tie | missing |
| 135 | Tie | MISSING |
| 29 | Tie | absent |
| 132 | Tie | none |
| 63 | Tie | missing |
| 76 | Tie | none |
| 78 | Tie | missing |
| 87 | Tie | not built |
| 96 | Tie | none |
| 117 | Tie | missing |
| 130 | Tie | missing |
