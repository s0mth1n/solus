"""Every receipt in docs/REGRESSIONS.md names a test that exists (issue #183).

The file's own header says a row whose test no longer exists is a row to delete
rather than to believe. Nothing checked that, so twelve rows named tests that
were defined nowhere and one named a file missing from the tree. This is the
check: crude on purpose, because the rot is crude - a rename leaves a name
behind and nothing notices.

Two things are allowed to be absent, and both are declared here rather than
silently skipped: the parked file test_pdf_gate.py (taken off the trunk in
22056b65 until its code lands, declared in the doc header), and this check's own
name.
"""

import os
import re
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]
DOC = ROOT / "docs" / "REGRESSIONS.md"
TESTS = ROOT / "backend" / "tests"

#: A file the doc header declares as parked, with the commit that parked it.
PARKED_FILES = {"test_pdf_gate.py"}


def _defined():
    """Every test function defined in the suite, and every module name."""
    funcs, mods = set(), set()
    for p in TESTS.glob("test_*.py"):
        mods.add(p.stem)
        text = p.read_text(encoding="utf-8", errors="replace")
        funcs |= set(re.findall(r"^def (test_[A-Za-z0-9_]+)", text, re.M))
    return funcs, mods


def test_every_receipt_names_a_test_that_exists():
    doc = DOC.read_text(encoding="utf-8")
    funcs, mods = _defined()
    named = set(re.findall(r"\b(test_[A-Za-z0-9_]+)\b", doc))
    missing = sorted(n for n in named
                     if n not in mods and n not in funcs
                     and (n + ".py") not in PARKED_FILES
                     and not n.endswith("_")          # test_sb7_* style globs
                     and n != "test_regression_receipts")   # this file's own name
    assert not missing, (
        "docs/REGRESSIONS.md names tests that are defined nowhere: "
        + ", ".join(missing))


def test_every_receipt_names_a_file_that_exists():
    doc = DOC.read_text(encoding="utf-8")
    named = set(re.findall(r"tests/([A-Za-z0-9_]+\.py)", doc))
    missing = sorted(f for f in named
                     if f not in PARKED_FILES
                     and not os.path.exists(TESTS / f))
    assert not missing, (
        "docs/REGRESSIONS.md names test files that are not in the tree: "
        + ", ".join(missing))


def test_a_parked_file_is_declared_in_the_doc():
    """The allowlist above must be visible to a reader of the doc, not only to
    this test: a parked receipt that the header does not mention is rot with an
    excuse."""
    doc = DOC.read_text(encoding="utf-8")
    for f in PARKED_FILES:
        assert f in doc, f"{f} is allowed here but the doc never mentions it"
