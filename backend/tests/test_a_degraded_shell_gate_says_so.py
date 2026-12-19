"""A box without the shell gate's parser says so.

risk.py catches the ImportError and lets the older tiers stand, which is the
right behaviour - a box must not refuse to start over a parser - and it was
invisible. On a machine where the tree-sitter wheels did not install, the
product ran with the weaker gate and said nothing about it, which is the
shape of failure the rest of this work removed: a gate that is absent and
does not say so.

It belongs where the other facts about the box are, so it is a doctor check
and not a warning on every turn.
"""
import sys

from solus import doctor
from test_core import make_app, make_unimportable


def _check(report, cid):
    return next((c for c in report["checks"] if c["id"] == cid), None)


def test_a_whole_box_says_the_gate_is_whole(tmp_path, monkeypatch):
    """The other side of the line: a box that has the parser says so. The
    stub stands in for the wheels so the positive branch is pinned on a box
    that may not have them."""
    import types
    monkeypatch.setitem(sys.modules, "solus.shellgate",
                        types.ModuleType("solus.shellgate"))
    app, srv = make_app(tmp_path, [])
    try:
        report = doctor.doctor(app)
    finally:
        srv.stop()
    got = _check(report, "shell_gate")
    assert got is not None, [c["id"] for c in report["checks"]]
    assert got["level"] == "ok", got


def test_a_box_without_the_parser_says_the_gate_is_degraded(tmp_path,
                                                            monkeypatch):
    app, srv = make_app(tmp_path, [])
    try:
        # the wheels are not installed: the module is not importable.
        # Both halves of that - sys.modules and the attribute the import
        # machinery left on the package - or the stub is bypassed on a box
        # where another file has already imported the gate (12-19).
        make_unimportable(monkeypatch, "solus.shellgate")
        report = doctor.doctor(app)
        try:
            from solus import shellgate  # noqa: F401
            raised = False
        except Exception:
            raised = True
        assert raised, "the fake outage did not take"
    finally:
        srv.stop()
    got = _check(report, "shell_gate")
    assert got is not None, [c["id"] for c in report["checks"]]
    assert got["level"] == "warn", got
    assert "degraded" in got["message"], got
    assert "older tiers" in got["message"], got
    assert "tree-sitter" in got["fix"], got


def test_the_line_matches_this_box(tmp_path):
    """Whatever this box is, the doctor says which - the check is not a
    constant. On the box that found the defect the parser is missing, and
    this is the line that would have said so."""
    try:
        import tree_sitter_bash  # noqa: F401
        has_parser = True
    except Exception:
        has_parser = False
    app, srv = make_app(tmp_path, [])
    try:
        got = _check(doctor.doctor(app), "shell_gate")
    finally:
        srv.stop()
    assert got is not None, got
    assert got["level"] == ("ok" if has_parser else "warn"), got
