"""The interpreter table is data, and every name in it is read.

`risk._INTERP_NAME` decides whether a pipe stage is a program that runs its
stdin as code, and a name in that table with no row of its own is a table that
can lose an entry - or gain a misspelling - without anything going red. This
iterates what the module declares instead of naming one language per test, so
a name added later is covered by the existing test and a name dropped or
misspelled reds here.

PINNED AGAINST solus/risk-masking, where the table first exists.
"""
import re

import pytest

from solus import risk


def _declared():
    """The alternatives the module's own pattern is built from."""
    pat = risk._INTERP_NAME.pattern
    body = pat
    for pre in ("^(?:", "^(", "("):
        if body.startswith(pre):
            body = body[len(pre):]
            break
    if body.endswith(")$"):
        body = body[:-2]
    elif body.endswith(")"):
        body = body[:-1]
    names = []
    for alt in body.split("|"):
        m = re.match(r"[A-Za-z0-9_.]+", alt)
        if m:
            names.append(m.group(0))
    return names


# the spellings the product claims to read; a drop or a typo in the table
# reds against this list
CANONICAL = (
    "python", "pypy", "perl", "ruby", "php", "node", "xonsh", "elvish", "nu",
    "tcsh", "csh", "ash", "mksh", "yash", "posh", "osascript", "tclsh",
    "wish", "expect", "Rscript", "julia", "guile", "racket",
)


def test_every_declared_name_is_read_as_an_interpreter():
    declared = _declared()
    assert declared, "the table parsed to nothing, so this proves nothing"
    missed = [n for n in declared if not risk._is_interp(n)]
    assert not missed, ("declared but not recognised: %s" % missed)


def test_every_canonical_name_is_declared():
    declared = set(_declared())
    missing = [n for n in CANONICAL if n not in declared]
    assert not missing, ("the table no longer declares: %s" % missing)


@pytest.mark.parametrize("name", ["ls", "curl", "grep", "awk", "sed"])
def test_an_ordinary_program_is_not_an_interpreter(name):
    assert not risk._is_interp(name)
