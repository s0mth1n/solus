"""A new date computed from the process clock fails here, loudly.

The app speaks in HIS zone (`cfg.timezone`); a CI runner's process zone is UTC.
On 12-20 at midnight IST a whole family of tests went red at once because they
asked the process for "today" - the prune's age, the worker prompt's date, the
recall stamp, the daily-notes window and the history-by-day scenario - and every
one of them had been green on his phone, where the two zones agree.

That family going red once is a bug. Twice would be a decision. The lines that
still do it are listed, by their text, in `process_clock_dates_allow.txt`, and
any new one fails this test with its file and line.

The forms that count are the ones someone would actually write: `date.today()`,
`datetime.date.today()`, `time.localtime(time.time())`, `time.strftime` with a
date format, and - added after review found the hole - `datetime.now()` with no
argument, `datetime.today()`, and `time.strftime("%Y%m%d")`. A call that passes
a zone (`datetime.now(ZoneInfo(...))`) is not matched: it asked the right clock.
"""
import pathlib
import re

HERE = pathlib.Path(__file__).resolve().parent
BACKEND = HERE.parent
ALLOW = HERE / "process_clock_dates_allow.txt"

PATTERNS = (
    re.compile(r"time\.localtime\(time\.time\(\)"),
    re.compile(r"\bdate\.today\(\)"),
    re.compile(r'datetime\.today\(\s*\)'),
    re.compile(r'datetime\.now\(\s*\)'),
    re.compile(r'time\.strftime\("%Y-%m-%d"\)'),
    re.compile(r'time\.strftime\("%Y%m%d"\)'),
)


def _allowed() -> set:
    """Entries are the lines beginning with `| `.

    The marker is not decoration: an entry can itself be a comment line, so
    "ignore anything starting with #" would silently drop exactly the prose
    entries this file exists to record. That mistake made the guard flag a line
    it had already been told about.
    """
    out = set()
    for line in ALLOW.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("| "):
            out.add(line[2:])
    return out


def _found() -> list:
    hits = []
    for d in ("tests", "evals"):
        for p in sorted((BACKEND / d).rglob("*.py")):
            if p.name == pathlib.Path(__file__).name:
                continue          # this file names the patterns, it does not use them
            for i, line in enumerate(
                    p.read_text(errors="ignore").splitlines(), 1):
                if any(pt.search(line) for pt in PATTERNS):
                    hits.append((f"{p.relative_to(BACKEND)}:{i}", line.strip()))
    return hits


def test_no_new_date_is_computed_from_the_process_clock():
    allowed = _allowed()
    new = [loc for loc, text in _found() if text not in allowed]
    assert not new, (
        "these compute a date from the PROCESS clock, which is not his zone - "
        "on a CI runner that is a different day after midnight IST:\n  "
        + "\n  ".join(new)
        + "\n\nCompute it in his zone (datetime.now(ZoneInfo(cfg.timezone))) or, "
          "if it is deliberate, add the line's TEXT to "
          "tests/process_clock_dates_allow.txt with the reason in the commit.")
