"""A row that says "built" must name a file that is there.

THE COLUMN'S VALUE IS THAT A READER CAN FOLLOW A PATH (issue #135). A row marked
built names the file and the test that pin the mechanism; nothing checked those
names, so a rename or a deletion left the column saying "built" with a path that
no longer exists. That is worse than no column: it spends the reader's trust on
a dead end, and it is exactly how the column was wrong twice on its first pass -
rows 22 and 32 were marked not built while the code was in the tree.

Only the rows that claim something are checked. A row marked "Not built" or
"Skipped" may name a file that is deliberately absent, and that is not a lie.
"""
import os
import re

# the statuses that claim code exists, and so must name a file that does
BUILT_PREFIXES = ("Built.", "Built in part")
FILE_RE = re.compile(r"`([A-Za-z0-9_][A-Za-z0-9_./-]*\.py)`")
COLS = 8


def cells(line: str) -> list:
    if not line.strip().startswith("|"):
        return []
    return [c.strip() for c in re.split(r"(?<!\\)\|", line)[1:-1]]


def findings(text: str, backend: str) -> list:
    """[{row, path, line}] for every built row naming a file that is not there."""
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        c = cells(line)
        if len(c) != COLS or not c[0].isdigit():
            continue
        status = c[7]
        if not status.startswith(BUILT_PREFIXES):
            continue
        for path in FILE_RE.findall(status):
            if not os.path.exists(os.path.join(backend, path)):
                out.append({"row": c[0], "path": path, "line": n})
    return out
