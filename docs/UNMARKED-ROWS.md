# The rows without a check

Read at main `aa87d2c0e` on 2026-12-20, from a `scripts/score_audit.py --resolve` pass at that commit. The previous read was main `a2fb7c9a` on 2026-12-18, when 101 of 140 rows carried a marker.

**141 of the 143 rows carry a claim marker. 2 do not: rows 13 and 138, and both carry no weight. No scored row is unmarked.** The 12 scored rows carrying 27 of the table's weight that the 12-18 read listed in section A have all gained markers since, so that section is empty now and those rows sit on the board with their checks.

A row is counted here only if it is scored, has no marker, and its Solus cell describes something that exists. A row whose cell is None or empty has nothing to mark, and its verdict is an honest absence rather than a gap in the evidence; inventing a marker for one would claim a check on a feature that is not there.

A marker is a claim the audit can follow to a symbol or a test. A row without one rests on prose, and prose has been wrong about this tree in both directions: it claimed built work was missing, and it claimed behaviour nothing proved.

**A marker is not a proof.** A marker that resolves can still name the wrong test - row 86 did, and its row was green with nothing that could be broken. So "no scored row is unmarked" says the board can be followed, not that every follow lands.

This is the work queue. One lane takes one row, adds the check the row needs, and the fraction moves. A row leaves this list when its check exists and reds when the code it describes is reverted.

## A. Scored and unmarked (0 rows)

None at `aa87d2c0e`.

The live holes are four markers that do not resolve against the tree: rows 135, 79, 99 and 131 each name something the commit does not have, and the audit reports each as a row with `missing` entries. #4 repairs all four. That is a resolution failure rather than an absent marker, and it is the shape a sweep misses, because the row still carries a marker and the count still says it is covered.

## B. Unmarked rows (2, both carrying no weight)

These move nothing in the figure, and they are listed so nobody reads an empty scored queue as a board with nothing left to check.

| Row | Verdict | Weight | What the row records |
|---|---|---|---|
| 13 | Not comparable | 0 | Side chats and session list/resume/rename/snooze |
| 138 | Tie | 0 | The installer's closing block contradicts its own health read |

Both are weight 0 for a stated reason - row 13 is not relevant to what the product is, and row 138 records a decision - so a check on either would not move the score. They are still the only two rows on the board that rest on prose alone.
