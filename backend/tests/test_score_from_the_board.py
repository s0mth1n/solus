"""The figure comes from the board, every time it is asked (main 12-16).

He asked "what is the percentage" four times in one night and each answer was an
audit run by hand. /score answers it: the published figure computed from
docs/COMPARISON.md at the moment it is asked, the audited figure from the last
audit artifact, and the rows that moved since.

What is pinned here, in the order the rules matter:

  * the arithmetic is the audit's own - a change to a verdict in the file moves
    the number, and the number matches what scripts/score_audit.py computes
    from the same rows;
  * a board that cannot be read produces a reply with no number in it at all;
  * an audit taken against a different board is never printed as current, and
    its rows that moved are named;
  * an audit that is missing or stale starts one, once, and says so.
"""
import importlib.util
import os
import pickle
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from solus import scoreboard  # noqa: E402
from solus.store import Store  # noqa: E402
from test_core import make_app, run  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BOARD = os.path.join(os.path.dirname(REPO), "docs", "COMPARISON.md")
PERCENT = re.compile(r"\d+(?:\.\d+)?\s*%|\b\d{2}\.\d\b")


def _board_text():
    with open(BOARD, encoding="utf-8") as fh:
        return fh.read()


def _repo(tmp_path, text):
    """A throwaway repo with one board in it."""
    root = tmp_path / "repo"
    (root / "docs").mkdir(parents=True)
    (root / "docs" / "COMPARISON.md").write_text(text, encoding="utf-8")
    (root / "backend" / "scripts").mkdir(parents=True)
    (root / "backend" / "scripts" / "score_audit.py").write_text(
        "# stand-in: the tests never let it run\n", encoding="utf-8")
    return str(root)


def _audit_module():
    spec = importlib.util.spec_from_file_location(
        "score_audit_for_test",
        os.path.join(REPO, "scripts", "score_audit.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _artifact(data_dir, head="abc123", audited=None):
    with open(os.path.join(data_dir, scoreboard.ARTIFACT), "wb") as fh:
        pickle.dump({"head": head, "audited": audited or {}, "proofs": {}}, fh)


def test_the_runtime_figure_is_the_audits_own_arithmetic():
    """Two implementations, one number: if they ever disagree, one of them is
    lying about the board and the reader has no way to tell which."""
    audit = _audit_module()
    text = _board_text()
    rows = audit.rows_of(text)
    theirs = audit.compute(rows, {}, downgrade=False)
    ours = scoreboard.figure(text)
    assert ours["percent"] == theirs["score"], (ours, theirs)
    assert ours["weight"] == theirs["weight"]
    assert ours["count"] == len(rows)


def test_a_changed_verdict_moves_the_number(tmp_path):
    """The test that reds if the number is hardcoded: the same code, a
    different board, a different figure."""
    text = _board_text()
    before = scoreboard.figure(text)
    # take a behind row and make it a tie: the figure has to move up
    # a row that is scored and not already full: raising it must raise the
    # total, so a figure that does not move is a figure that is not computed
    scored = [(rid, got) for rid, got in before["rows"].items()
              if got["points"] < got["weight"]]
    assert scored, "the board has no row that can move"
    rid, got = scored[0]
    new_verdict = ("Tie" if got["verdict"].lower().endswith("ahead")
                   else "Solus ahead")
    changed = "\n".join(
        (ln.replace(got["verdict"], new_verdict, 1)
         if scoreboard._cells(ln)[:1] == [rid] else ln)
        for ln in text.splitlines())
    after = scoreboard.figure(changed)
    assert after["percent"] > before["percent"], (before, after)


def test_a_board_that_cannot_be_read_produces_no_number_at_all(tmp_path):
    st = Store(str(tmp_path))
    root = _repo(tmp_path, "nothing here is a table\n")
    said = scoreboard.answer(st, st.data_dir, root=root)
    assert "unavailable" in said
    assert not PERCENT.search(said), said
    assert "52" not in said


def test_no_board_on_the_box_says_which_thing_is_missing(tmp_path):
    st = Store(str(tmp_path))
    said = scoreboard.answer(st, st.data_dir, root=str(tmp_path))
    assert "unavailable" in said and "COMPARISON.md" in said
    assert not PERCENT.search(said)


def test_with_no_audit_it_says_so_and_starts_one(tmp_path, monkeypatch):
    st = Store(str(tmp_path))
    root = _repo(tmp_path, _board_text())
    calls = []
    monkeypatch.setattr(scoreboard, "start",
                        lambda d, r: calls.append(r) or "started")
    said = scoreboard.answer(st, st.data_dir, root=root)
    # THE PIN IS THE BOARD'S OWN FIGURE, NOT A NUMBER FROM THE DAY IT WAS
    # WRITTEN (gate 3, 12-17): this asserted "52.2" while the board computed
    # 54.7, so it had been red and unnoticed since the rows moved. A test of
    # the reporting path must read the figure it is reporting.
    want = str(scoreboard.figure(_board_text())["percent"])
    assert want in said, said
    # the figure has to be internally consistent as well as printed: points
    # over weight is the percentage, so a board that computes a wrong figure
    # still fails here rather than only agreeing with whatever it finds
    fig = scoreboard.figure(_board_text())
    assert round(100.0 * fig["points"] / fig["weight"], 1) == fig["percent"], fig
    assert "No audit has been run" in said and "started one" in said
    assert calls == [root]


def test_an_audit_against_this_board_is_reported_as_current(tmp_path):
    st = Store(str(tmp_path))
    root = _repo(tmp_path, _board_text())
    audited = {r: {"state": "here"} for r in
               scoreboard.figure(_board_text())["rows"]}
    _artifact(st.data_dir, head="deadbeefcafe", audited=audited)
    said = scoreboard.answer(st, st.data_dir, root=root)
    want = str(scoreboard.figure(_board_text())["percent"])
    assert want in said and "deadbeefcafe" in said
    assert "has not moved" in said


def test_an_audit_against_another_board_is_not_printed_as_current(
        tmp_path, monkeypatch):
    st = Store(str(tmp_path))
    root = _repo(tmp_path, _board_text())
    monkeypatch.setattr(scoreboard, "start", lambda d, r: "started")
    # the artifact knows a row the board no longer has, and is missing one
    _artifact(st.data_dir, head="0123456789ab",
              audited={"9999": {"state": "here"}})
    said = scoreboard.answer(st, st.data_dir, root=root)
    assert "NOT this number" in said, said
    assert "#9999 has left the board" in said
    assert "started a fresh audit" in said


def test_a_running_audit_is_named_rather_than_started_twice(tmp_path,
                                                            monkeypatch):
    st = Store(str(tmp_path))
    root = _repo(tmp_path, _board_text())
    monkeypatch.setattr(scoreboard, "start", lambda d, r: "already")
    _artifact(st.data_dir, head="aa", audited={"9999": {"state": "here"}})
    said = scoreboard.answer(st, st.data_dir, root=root)
    assert "already running" in said


def test_a_lock_whose_process_is_gone_is_not_a_lock(tmp_path):
    st = Store(str(tmp_path))
    with open(scoreboard._lock_path(st.data_dir), "w") as fh:
        fh.write('{"pid": 999999}')
    assert scoreboard.running(st.data_dir) is None


def test_the_score_command_answers_in_chat(tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, {"front": [], "quick": []})
    monkeypatch.setattr(scoreboard, "repo_root",
                        staticmethod(lambda d=None: os.path.dirname(REPO)))
    # NO REAL AUDIT FROM A CHAT TEST (12-19). With no artifact /score starts
    # one, and this test let it: a detached score_audit --resolve against the
    # whole repo, which ran pytest file by file for ten minutes after the
    # suite had exited. Starting it is pinned by recording the call, as the
    # other /score tests here do; the audit itself is score_audit's to test.
    started = []
    monkeypatch.setattr(scoreboard, "start",
                        lambda d, r: started.append(r) or "started")
    try:
        run(app._command("/score", {"message_id": 1}))
        said = [b for k, b in app.tg.sent if k == "text"][-1]
        want = str(scoreboard.figure(_board_text())["percent"])
        assert want in said and "board now" in said, said
        assert started == [os.path.dirname(REPO)], started
    finally:
        srv.stop()
