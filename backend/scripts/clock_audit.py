#!/usr/bin/env python3
"""How many tests touch the clock, and how many of them pin it.

Run from backend/:  python scripts/clock_audit.py

The definitions are here, in code, because a number in a docstring that
nobody can re-derive is a claim. Three of them decide every count below:

  A CLOCK PIN is any of:
    - a call with a keyword argument now=... (the product takes its clock as
      an argument on the paths that matter, and passing it IS the pin);
    - an assignment to app._local_now (the front door hands its own clock
      down, so overriding it pins every path under it);
    - setattr(<module>, "time"/"datetime", ...), the process-clock patch;
    - a call to a local helper named _at/_pin/_freeze/_clock*.

  A REAL CLOCK READ is a call to now()/today()/utcnow()/monotonic(), or a
  bare time(). fromtimestamp(), timestamp() and strftime() are NOT reads:
  they format or convert a value the test already holds, and counting them
  as reads is what made a first pass report 109 pinned instead of 294.

  A DATE TOKEN is, inside the test function and outside its docstring:
  an ISO date, a month-and-day or day-and-month, a weekday name, a clock
  time in a string constant; or a datetime(y, m, d, ...) / date(y, m, d)
  construction with integer arguments. Prose in comments is not a token.

Only test functions (def test_*) are counted.
"""

import ast
import glob
import io
import os
import re

ISO = re.compile(r"\b20\d\d-\d\d-\d\d\b")
MONTH_DAY = re.compile(r"\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)"
                       r"[a-z]*\.?\s+\d{1,2}\b")
DAY_MONTH = re.compile(r"\b\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|"
                       r"Nov|Dec)[a-z]*\b")
WEEKDAY = re.compile(r"\b(?:Mon|Tues|Wed|Thu|Thur|Thurs|Fri|Sat|Sun)"
                     r"(?:day|sday|nesday|rsday|urday)?\b")
CLOCK = re.compile(r"\b\d{1,2}(?::\d\d)?\s*(?:am|pm)\b", re.I)
HELPER = ("_at", "_pin", "_freeze", "_clock")
REAL_READS = ("now", "today", "utcnow", "monotonic")


def _docstring_ids(fn):
    ids = set()
    body = fn.body
    if body and isinstance(body[0], ast.Expr) and \
            isinstance(body[0].value, ast.Constant) and \
            isinstance(body[0].value.value, str):
        ids.add(id(body[0].value))
    return ids


def classify(fn):
    doc = _docstring_ids(fn)
    tokens = set()
    pinned = False
    real_read = False
    for node in ast.walk(fn):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) \
                and id(node) not in doc:
            text = node.value
            for tag, rx in (("iso", ISO), ("month_day", MONTH_DAY),
                            ("day_month", DAY_MONTH), ("weekday", WEEKDAY),
                            ("clock", CLOCK)):
                if rx.search(text):
                    tokens.add(tag)
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Attribute) and \
                        target.attr == "_local_now":
                    pinned = True
        if isinstance(node, ast.Call):
            if any(kw.arg == "now" for kw in node.keywords if kw):
                pinned = True
            name = getattr(node.func, "id", None) or \
                getattr(node.func, "attr", None) or ""
            if name == "setattr" and any(
                    isinstance(a, ast.Constant) and
                    a.value in ("time", "datetime") for a in node.args):
                pinned = True
            if name.startswith(HELPER):
                pinned = True
            if isinstance(node.func, ast.Attribute) and \
                    node.func.attr in REAL_READS:
                real_read = True
            if name == "datetime" or name == "date":
                ints = [a for a in node.args
                        if isinstance(a, ast.Constant) and
                        isinstance(a.value, int)]
                if len(ints) >= 3:
                    tokens.add("built")
    return tokens, pinned, real_read


def main():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    total = touched = pinned = unpinned = calendar = calendar_read = 0
    pinned_any = 0
    for path in sorted(glob.glob(os.path.join(root, "tests", "*.py"))):
        try:
            tree = ast.parse(io.open(path, encoding="utf-8").read())
        except (SyntaxError, UnicodeDecodeError):
            continue
        for fn in ast.walk(tree):
            if not (isinstance(fn, ast.FunctionDef) and
                    fn.name.startswith("test_")):
                continue
            total += 1
            tokens, is_pinned, reads = classify(fn)
            if is_pinned:
                pinned_any += 1
            if not tokens:
                continue
            touched += 1
            if is_pinned:
                pinned += 1
                continue
            unpinned += 1
            if tokens & {"iso", "month_day", "day_month", "weekday", "built"}:
                calendar += 1
                if reads:
                    calendar_read += 1
    print(f"test functions scanned: {total}")
    print(f"pin the clock in some form (any test): {pinned_any}")
    print(f"touch a date/clock token: {touched}")
    print(f"  of those, pinned: {pinned}")
    print(f"  of those, no pin of any kind: {unpinned}")
    print(f"    with a calendar literal: {calendar}")
    print(f"    and a real clock read: {calendar_read}")


if __name__ == "__main__":
    main()
