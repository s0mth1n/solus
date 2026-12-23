"""The mechanism status column is checked, not trusted.

A row marked built names the file and the test that pin the mechanism. If that
file is renamed or deleted the column keeps saying "built", and a reader follows
a path that is not there - which is worse than no column at all. A row marked
not built may name a file that is deliberately absent, and that is not checked.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import mechanism_status as ms

HEAD = ("| Rank | Find | Source (bot, file) | Why it matters for Solus | "
        "Fit | Effort | Licence | Status |")


def _row(rank, status):
    return (f"| {rank} | a find | peer, file.md | why | 3 | S | MIT | {status} |")


def test_a_built_row_naming_a_real_file_is_clean(tmp_path):
    (tmp_path / "stick").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "stick" / "real.py").write_text("x = 1\n")
    (tmp_path / "tests" / "test_x.py").write_text("def test_x():\n    pass\n")
    text = "\n".join([HEAD, _row(1, "Built. `solus/real.py`, pinned by `tests/test_x.py`.")])
    assert ms.findings(text, str(tmp_path)) == []


def test_a_built_row_naming_a_missing_file_names_that_row(tmp_path):
    text = "\n".join([HEAD, _row(7, "Built. `solus/gone.py`, pinned by `tests/test_x.py`.")])
    got = ms.findings(text, str(tmp_path))
    assert got and got[0]["row"] == "7" and got[0]["path"] == "solus/gone.py"


def test_a_partly_built_row_is_checked_too(tmp_path):
    text = "\n".join([HEAD, _row(32, "Built in part. `solus/absent.py` is the half that exists.")])
    assert [f["row"] for f in ms.findings(text, str(tmp_path))] == ["32"]


def test_a_not_built_row_may_name_a_file_that_is_absent(tmp_path):
    text = "\n".join([HEAD, _row(8, "Not built. No `solus/triage.py` anywhere.")])
    assert ms.findings(text, str(tmp_path)) == []


def test_the_real_table_names_only_files_that_are_there():
    # the live doc, against the live tree: this is the check the gate runs
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    doc = os.path.join(os.path.dirname(here), "docs", "COMPARISON.md")
    text = open(doc, encoding="utf-8").read()
    assert ms.findings(text, here) == []
