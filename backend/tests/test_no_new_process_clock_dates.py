"""A new date computed from the process clock fails here, loudly.

The app speaks in HIS zone (`cfg.timezone`); a CI runner's process zone is UTC.
On 12-20 at midnight IST a whole family of tests went red at once because they
asked the process for "today" - the prune's age, the worker prompt's date, the
recall stamp, the daily-notes window and the history-by-day scenario - and every
one of them had been green on his phone, where the two zones agree.

That family going red once is a bug. Twice would be a decision. The lines that
still do it are listed in `process_clock_dates_allow.txt`, and any new one fails
here with its file and line.

Two guards, because a name-based check has two ways round it:

1. the forms someone actually writes - `date.today()`, `datetime.date.today()`,
   `time.localtime(time.time())`, `time.strftime` with a date format,
   `datetime.now()`, `datetime.today()` and `time.strftime("%Y%m%d")`. A call
   that passes a zone is not matched: it asked the right clock.
2. an import that hides the names from the patterns - an **alias**
   (`from datetime import datetime as dt`, so `dt.now().date()` matches
   nothing), or a **bare from-import** of the functions that compute a date
   (`from time import strftime`, then `strftime("%Y-%m-%d")`, which carries
   neither the `time.` prefix nor an `as`). The alias or the bare import is
   itself the signal that someone is working around a name-based check.

**This is a name-based check and it has limits.** It closes the ways round it
that anyone has actually written: the date idioms, an alias, and a bare
from-import of the clock functions. It does not close a name that never appears
in any pattern - a helper of one's own that wraps the clock, or a module that
re-exports it - and it is not meant to: a guard that states its own limits is
worth more than one that implies it has none. When someone finds another way
round it, the fix is to add that shape here with the reproduction, the way
these were added.

Entries are keyed on FILE **and TEXT**. A line number is a moving target, and
text alone would let the same line in another file pass.
"""
import pathlib
import re

HERE = pathlib.Path(__file__).resolve().parent
BACKEND = HERE.parent
DATES = HERE / "process_clock_dates_allow.txt"
ALIASES = HERE / "process_clock_aliases_allow.txt"

PATTERNS = (
    re.compile(r"time\.localtime\(time\.time\(\)"),
    re.compile(r"\bdate\.today\(\)"),
    re.compile(r"datetime\.today\(\s*\)"),
    re.compile(r"datetime\.now\(\s*\)"),
    re.compile(r'time\.strftime\("%Y-%m-%d"\)'),
    re.compile(r'time\.strftime\("%Y%m%d"\)'),
)
ALIAS = re.compile(
    r"^\s*(import\s+(datetime|time)\s+as\s+\w+"
    r"|from\s+(datetime|time)\s+import\s+\w+\s+as\s+\w+)")
# A BARE from-import of the clock functions (12-21). `from time import
# strftime` then `strftime("%Y-%m-%d")` carries neither the `time.` prefix the
# date patterns need nor an `as` the alias guard needs, so it walked past both.
# Only these three names, and only from `time`: `from datetime import datetime`
# is written all over the tree and its calls still read `datetime.now()`, which
# the date pattern already sees.
BARE = re.compile(
    r"^\s*from\s+time\s+import\s+.*\b(strftime|localtime|gmtime)\b")


def _entries(path: pathlib.Path) -> set:
    """Entries are the lines beginning with `| `, as (file, text).

    The marker is not decoration: an entry can itself be a comment line, so
    "ignore anything starting with #" would silently drop exactly the prose
    entries the file exists to record.
    """
    out = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("| "):
            where, _, text = line[2:].partition("|")
            out.add((where.strip(), text.strip()))
    return out


def _scan():
    dates, aliases = [], []
    for d in ("tests", "evals"):
        for p in sorted((BACKEND / d).rglob("*.py")):
            if p.name == pathlib.Path(__file__).name:
                continue          # this file names the patterns, it does not use them
            rel = str(p.relative_to(BACKEND))
            for i, line in enumerate(
                    p.read_text(errors="ignore").splitlines(), 1):
                text = line.strip()
                if any(pt.search(line) for pt in PATTERNS):
                    dates.append((rel, text, f"{rel}:{i}"))
                if ALIAS.search(line) or BARE.search(line):
                    aliases.append((rel, text, f"{rel}:{i}"))
    return dates, aliases


def test_no_new_date_is_computed_from_the_process_clock():
    allowed = _entries(DATES)
    dates, _ = _scan()
    new = [loc for rel, text, loc in dates if (rel, text) not in allowed]
    assert not new, (
        "these compute a date from the PROCESS clock, which is not his zone - "
        "on a CI runner that is a different day after midnight IST:\n  "
        + "\n  ".join(new)
        + "\n\nCompute it in his zone (datetime.now(ZoneInfo(cfg.timezone))) or, "
          "if it is deliberate, add the file and the line's TEXT to "
          "tests/process_clock_dates_allow.txt with the reason in the commit.")


def test_no_new_aliased_clock_import():
    allowed = _entries(ALIASES)
    _, aliases = _scan()
    new = [loc for rel, text, loc in aliases if (rel, text) not in allowed]
    assert not new, (
        "these alias datetime or time, which walks past the date guard in one "
        "rename (dt.now().date() matches nothing):\n  "
        + "\n  ".join(new)
        + "\n\nImport the module by name, or if the alias is deliberate add the "
          "file and the line's TEXT to tests/process_clock_aliases_allow.txt "
          "with the reason in the commit.")
