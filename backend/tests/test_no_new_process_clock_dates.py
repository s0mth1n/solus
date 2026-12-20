"""A new date computed from the process clock fails here, loudly.

The app speaks in HIS zone (`cfg.timezone`); a CI runner's process zone is UTC.
On 12-20 at midnight IST a whole family of tests went red at once because they
asked the process for "today" - the prune's age, the worker prompt's date, the
recall stamp, the daily-notes window and the history-by-day scenario - and each
of them had been green on his phone, where the two zones agree.

That family going red once is a bug. Twice would be a decision. So the existing
uses are listed, with a reason, in `process_clock_dates_allow.txt`, and any new
one fails this test with its file and line. Adding a line there is allowed; it
has to be deliberate, and the commit that adds it should say why.
"""
import pathlib
import re

import pytest

HERE = pathlib.Path(__file__).resolve().parent
BACKEND = HERE.parent
ALLOW = HERE / "process_clock_dates_allow.txt"

PATTERNS = (
    re.compile(r"time\.localtime\(time\.time\(\)"),
    re.compile(r"\bdate\.today\(\)"),
    re.compile(r'time\.strftime\("%Y-%m-%d"\)'),
)


def _allowed() -> set:
    out = set()
    for line in ALLOW.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            out.add(line)
    return out


def _found() -> list:
    hits = []
    for d in ("tests", "evals"):
        for p in sorted((BACKEND / d).rglob("*.py")):
            for i, line in enumerate(
                    p.read_text(errors="ignore").splitlines(), 1):
                if any(pt.search(line) for pt in PATTERNS):
                    hits.append(f"{p.relative_to(BACKEND)}:{i}")
    return hits


def test_no_new_date_is_computed_from_the_process_clock():
    allowed = _allowed()
    new = [h for h in _found() if h not in allowed]
    assert not new, (
        "these compute a date from the PROCESS clock, which is not his zone - "
        "on a CI runner that is a different day after midnight IST:\n  "
        + "\n  ".join(new)
        + "\n\nCompute it in his zone (datetime.now(ZoneInfo(cfg.timezone))) or, "
          "if it is deliberate, add the line to tests/process_clock_dates_allow.txt "
          "with the reason in the commit.")
