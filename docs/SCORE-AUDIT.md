# The score, audited against the merged tree

Audited 2026-12-16 on `solus/integ` at ae4df67. The comparison file said
**40 out of 100**, and its own prose said 40.4 over 109 rows carrying weight
228. Neither number reproduces from the matrix on this tree, and one row's
verdict was not supported by the row's own cell.

## What the number is now

**38.3** over 108 scored rows carrying weight 227. Reproduce it with:

    cd backend && python3 scripts/score_audit.py --no-tests

The command reads the matrix, resolves what each row claims against the tree
(a named file, a module symbol, a `/v1` route, a config field, a named test),
and computes the score twice: once as published, once with every row whose
claimed code is missing - or whose named test fails here - scored as not
there. On this tree no row's claimed code is missing, so the two numbers
agree; what moved came from the matrix itself.

## What moved, row by row

| Row | Was | Is | Why |
|---|---|---|---|
| 48 | counted by nobody | OpenHands ahead, weight 3 | A stray `\|` inside the peers cell made the row ten cells wide, so no parser could read it and the published counts silently left it out. Escaped now; the row scores. |
| 89 | Solus ahead, weight 3 | Hermes ahead, weight 3 | The row is "Credential pool / multi-key rotation per provider" and its own cell says "One key per provider entry". Hermes and OpenClaw keep pools, auth profiles and rotation. A row whose cell says the capability is absent cannot be a row Solus leads. |
| 49 | Tie | Tie, cell corrected | The cell said "no rlimits"; `shellrun.py` sets RLIMIT_CPU, RLIMIT_AS, RLIMIT_FSIZE and RLIMIT_NOFILE. The verdict stands and the prose now says what is there. No process-group kill on timeout and no network block are still missing. |
| 114 | Tie | Tie, cell corrected | The cell said "None"; `asr.transcribe` exists and is wired into the voice-note path. The verdict stands. |

Net: 40 published (40.4 by its own arithmetic) -> 39.6 once the matrix parses
and every row is counted -> **38.3** with row 89's verdict corrected. The
number went **down**, and not because the code regressed: one row was scored
ahead on a capability its own cell says it lacks, and one row could not be
counted at all.

## What this audit cannot stand behind

98 of the 108 scored rows name nothing a machine can check: their cells
describe behaviour in prose, with no file, symbol, route, config field or
test to resolve. They keep their published verdicts and they are listed
below. They are not evidence for the number; they are the part of it this
command cannot verify. Closing that gap means giving every row a claim
marker, the way `docs/MATRIX-AUDIT.md` does on the newer branches.

## What moved

| Row | Feature | W | Published | Audited | Why |
|---|---|---|---|---|---|
| - | nothing moved | - | - | - | - |

## Rows that claim nothing checkable

These keep their published verdict. They are not evidence for the number; they are the part of it this command cannot stand behind.

| Row | W |
|---|---|
| 2 | 3 |
| 3 | 2 |
| 5 | 3 |
| 6 | 2 |
| 7 | 3 |
| 8 | 1 |
| 9 | 2 |
| 11 | 1 |
| 12 | 0 |
| 15 | 3 |
| 16 | 2 |
| 17 | 3 |
| 19 | 2 |
| 23 | 2 |
| 24 | 3 |
| 25 | 1 |
| 26 | 2 |
| 27 | 2 |
| 29 | 0 |
| 31 | 2 |
| 32 | 2 |
| 33 | 3 |
| 34 | 2 |
| 35 | 1 |
| 36 | 2 |
| 37 | 0 |
| 38 | 3 |
| 39 | 3 |
| 40 | 2 |
| 42 | 3 |
| 43 | 2 |
| 45 | 1 |
| 46 | 0 |
| 47 | 3 |
| 51 | 3 |
| 53 | 2 |
| 54 | 3 |
| 55 | 1 |
| 56 | 1 |
| 57 | 0 |
| 58 | 2 |
| 59 | 2 |
| 61 | 2 |
| 62 | 3 |
| 64 | 0 |
| 65 | 3 |
| 66 | 3 |
| 67 | 2 |
| 68 | 1 |
| 71 | 2 |
| 72 | 2 |
| 74 | 3 |
| 75 | 0 |
| 76 | 1 |
| 77 | 1 |
| 78 | 1 |
| 79 | 0 |
| 80 | 0 |
| 81 | 0 |
| 83 | 3 |
| 84 | 3 |
| 85 | 3 |
| 89 | 3 |
| 90 | 2 |
| 94 | 0 |
| 95 | 2 |
| 96 | 2 |
| 97 | 0 |
| 98 | 2 |
| 100 | 2 |
| 101 | 1 |
| 102 | 1 |
| 103 | 3 |
| 104 | 1 |
| 105 | 0 |
| 106 | 2 |
| 107 | 2 |
| 108 | 1 |
| 109 | 0 |
| 110 | 0 |
| 111 | 2 |
| 112 | 1 |
| 113 | 1 |
| 115 | 2 |
| 116 | 3 |
| 117 | 1 |
| 118 | 3 |
| 119 | 1 |
| 120 | 3 |
| 121 | 2 |
| 122 | 3 |
| 123 | 2 |
| 124 | 3 |
| 125 | 3 |
| 126 | 0 |
| 127 | 0 |
| 128 | 2 |
| 129 | 1 |
