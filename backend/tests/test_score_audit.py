"""The score audit's own tests: what a row's cell names, and how each kind
of claim is resolved against the tree.

The point of the command is that a row cannot be scored on a branch that is
not merged, so the resolver has to say "missing" for a file, a symbol, a
route or a config field the tree does not have, and "unverified" for a row
that names nothing at all. A wrong "missing" is as bad as a wrong "backed":
it downgrades a row for something that is there.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import score_audit as A


def test_a_cell_names_its_artefacts():
    n = A.named_in("browser.py + browser_ax.py: store.recall, /v1/memory/probe, "
                   "config: probe_enabled = True")
    assert "browser.py" in n["files"] and "browser_ax.py" in n["files"]
    assert ("store", "recall") in n["symbols"]
    assert "/v1/memory/probe" in n["routes"]
    assert ("probe_enabled", "True") in n["config"]


def test_a_file_extension_is_not_a_symbol():
    n = A.named_in("summ.py guards and store.recall")
    assert ("summ", "py") not in n["symbols"]
    assert ("store", "recall") in n["symbols"]


def test_a_missing_file_is_missing():
    a = A.audit_row("nonexistent_module_xyz.py does the work", {}, False)
    assert a["state"] == "missing"
    assert any("not in the tree" in m for m in a["missing"])


def test_a_present_file_is_backed():
    a = A.audit_row("store.py holds the schema", {}, False)
    assert a["state"] == "backed" and not a["missing"]


def test_a_missing_symbol_is_missing():
    a = A.audit_row("store.no_such_function_xyz does the work", {}, False)
    assert a["state"] == "missing"


def test_a_real_symbol_is_backed():
    a = A.audit_row("store.recall returns facts", {}, False)
    assert a["state"] == "backed", a


def test_a_route_is_checked_against_appapi():
    ok = A.audit_row("the app answers /v1/memory/probe", {}, False)
    assert ok["state"] == "backed"
    bad = A.audit_row("the app answers /v1/nothing_like_this_xyz", {}, False)
    assert bad["state"] == "missing"


def test_a_config_field_is_checked_against_config():
    ok = A.audit_row("config: probe_enabled = True", {}, False)
    assert ok["state"] == "backed"
    bad = A.audit_row("config: no_such_field_xyz = True", {}, False)
    assert bad["state"] == "missing"


def test_a_row_that_names_nothing_is_unverified_not_missing():
    a = A.audit_row("it works well and the owner likes it", {}, False)
    assert a["state"] == "unverified" and not a["missing"]


def test_a_row_whose_cell_contradicts_its_verdict_is_listed_as_a_doubt():
    rows = [["89", "Credential pool", "One key per provider entry", "peers",
             "Unknown", "Solus ahead", "3 core.", "", "D"],
            ["10", "Something", "a full implementation here", "peers",
             "Unknown", "Tie", "2 useful.", "", "D"]]
    got = A.doubts(rows)
    assert [d["row"] for d in got] == ["89"]


def test_the_matrix_parses_and_one_stray_pipe_does_not_hide_a_row():
    text = open(A.DOC, encoding="utf-8").read()
    rows = A.rows_of(text)
    ids = {r[0] for r in rows}
    assert "48" in ids and "89" in ids      # both were unreadable once
    for r in rows:
        assert len(r) == 9
