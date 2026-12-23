"""A score he is told is a score the script just produced.

The failure this file exists to prevent: he asks how the project scores, and
the answer is a number from a document written three branches ago. So the
answer path runs the audit, the run's own output is what gets said, a run
that could not happen is said to be stale with its date, and a stored figure
that disagrees with a fresh run is reported as a disagreement.
"""
import asyncio
import json
import os
import re
import time
from pathlib import Path

import pytest

from stick import scoreline, tools
from test_core import make_app, run
from test_never_silent import _drive, _quiet_front, _texts


_AUDIT = {"audited": {"score": 41.0, "scored": 100, "weight": 210,
                      "skipped": [{"row": "1", "why": "weight 0"}]},
          "unverified": [{"row": str(i)} for i in range(5)]}
_MATRIX = ("- **Score: 41 out of 100 against the best-of-field on each row** "
           "(audited 2026-12-01 against `main`: 41.0 over 100 scored rows "
           "carrying weight 210, in docs/SCORE-AUDIT.md)\n")


@pytest.fixture(autouse=True)
def _no_audit_outlives_its_test():
    """A REAL RUN STARTED HERE IS STOPPED HERE (12-19). Two tests in this file
    ask the real tree for its score, and the answer starts the real audit in
    the background on purpose - it takes minutes. The host guard found that
    audit, and the pytest it runs for its proofs, still going after the test
    was over. The answer not waiting is the behaviour under test; the run it
    started is ended the way the agent's own exit ends it."""
    yield
    scoreline.stop()


def _alive(pid: int) -> bool:
    """A process that is running, not one that is gone or a zombie."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            return fh.read().rsplit(b")", 1)[-1].split()[0] != b"Z"
    except (OSError, IndexError):
        return False


def _gone(*pids, within=5.0) -> bool:
    deadline = time.time() + within
    while time.time() < deadline:
        if not any(_alive(p) for p in pids):
            return True
        time.sleep(0.05)
    return False


def _holding_tree(tmp_path):
    """A tree whose audit starts a helper and then never finishes, the way a
    full audit outlasts the cap on a small box. Both pids are written down."""
    root = fake_tree(tmp_path)
    pids = tmp_path / "pids"
    script = Path(root) / "backend" / "scripts" / "score_audit.py"
    script.write_text(
        "import os, subprocess, time\n"
        "h = subprocess.Popen(['sleep', '300'], stdout=subprocess.DEVNULL,\n"
        "                     stderr=subprocess.DEVNULL)\n"
        f"open({str(pids)!r}, 'w').write(f'{{os.getpid()}} {{h.pid}}')\n"
        "time.sleep(300)\n")
    return root, pids


def _pids(path, within=10.0):
    deadline = time.time() + within
    while time.time() < deadline:
        try:
            got = [int(x) for x in path.read_text().split()]
            if len(got) == 2:
                return got
        except (OSError, ValueError):
            pass
        time.sleep(0.05)
    raise AssertionError("the audit never started")


def _kill(*pids):
    import signal as _sig
    for p in pids:
        try:
            os.kill(p, _sig.SIGKILL)
        except OSError:
            pass


def _score() -> str:
    """The matrix's own figure, formatted the way the answer writes it. No
    test pins the score of the day: it moves when a row is fixed."""
    return f'{scoreline.stored()["score"]:.1f}'


def fake_tree(tmp_path, out=None, code=0, err="the tree is on fire",
              matrix=None):
    """A tree whose audit script answers from the test, so the failure path
    is reachable without breaking the real one."""
    root = tmp_path / "repo"
    (root / "backend" / "scripts").mkdir(parents=True)
    (root / "docs").mkdir()
    script = root / "backend" / "scripts" / "score_audit.py"
    if code:
        script.write_text(f"import sys\nsys.stderr.write({err!r})\n"
                          f"sys.exit({code})\n")
    else:
        script.write_text("import json\n"
                          f"print(json.dumps({json.dumps(out or _AUDIT)}))\n")
    (root / "docs" / "COMPARISON.md").write_text(matrix or _MATRIX)
    return str(root)


# ---------- the figure the document carries ----------

def test_the_matrix_figure_is_read_with_the_date_it_was_produced():
    old = scoreline.stored()
    assert old["score"] > 0
    # THE DATE MOVES WITH THE AUDIT (12-18): this pinned "2026-12-16" and went
    # red the day the matrix was re-run on 12-17, saying nothing about the
    # product. What is under test is that the figure is read WITH the date the
    # document carries, so the date is checked against the document itself.
    import pathlib as _pl
    _matrix = (_pl.Path(scoreline.__file__).parent.parent.parent
               / scoreline.MATRIX_REL).read_text(encoding="utf-8")
    assert len(old["date"] or "") == 10 and old["date"] in _matrix, old["date"]
    # the counts move with the tree, like the score does: this test is about
    # the figure being read with its date, not about today's numbers (12-16)
    assert old["scored"] > 0 and old["weight"] > 0


# ---------- fresh ----------

# THE AUDIT DOES NOT SIT IN A REQUEST PATH (main 12-17). A full run takes over
# 119 seconds on this box - the proof pass is about a second a row across 106
# rows - and the cap was 120, so the old test asserted state == "fresh" and got
# "the audit ran past 120 seconds" every time. It was measuring the box. The
# shape that matters is: an answer arrives promptly, it says how old its
# numbers are, and a run that finishes updates them.
@pytest.mark.timeout(60)
def test_a_real_run_answers_promptly_and_says_how_old_its_numbers_are():
    t0 = time.time()
    a = scoreline.answer()
    took = time.time() - t0
    assert took < 5, f"the answer waited {took:.1f}s for the audit"
    assert a["state"] in ("fresh", "stale", "mismatch", "unknown"), a["text"]
    # the numbers carry their age, whichever figure they come from: the run's
    # age ("just now", "3 minutes ago") or the date the matrix was audited
    assert re.search(r"(just now|minutes? ago|hours? ago|dated \d{4}-\d{2}-\d{2})",
                     a["text"]), a["text"]
    assert "out of 100" in a["text"], a["text"]


def test_the_answer_arrives_before_the_audit_does(tmp_path):
    """The audit is slow on purpose here: 3 seconds. The first answer must not
    wait for it, and the next answer must be its numbers with their age."""
    root = fake_tree(tmp_path, out=_AUDIT)
    script = Path(root) / "backend" / "scripts" / "score_audit.py"
    script.write_text("import json, time\ntime.sleep(3)\n"
                      f"print(json.dumps({json.dumps(_AUDIT)}))\n")
    t0 = time.time()
    a = scoreline.answer(str(root))
    took = time.time() - t0
    assert took < 2, f"the answer waited {took:.1f}s for a 3-second audit"
    assert a["state"] == "stale", a["text"]     # nothing has finished yet
    assert "not it" in a["text"] or "still going" in a["text"], a["text"]
    assert "dated 2026-12-01" in a["text"], a["text"]
    # the run lands, and the next answer is its numbers, with its age
    deadline = time.time() + 30
    b = a
    while time.time() < deadline:
        b = scoreline.answer(str(root))
        if b["state"] == "fresh":
            break
        time.sleep(0.3)
    assert b["state"] == "fresh", b["text"]
    assert "41.0 out of 100" in b["text"], b["text"]
    assert re.search(r"(just now|minutes? ago)", b["text"]), b["text"]
    assert b["fresh"]["unverified"] == 5, b["fresh"]
    assert b["fresh"]["rows"] > b["fresh"]["scored"]


def test_a_run_with_the_tests_says_so(tmp_path):
    root = fake_tree(tmp_path, out={"audited": {"score": 41.0, "scored": 100,
                                                "weight": 210, "skipped": []},
                                    "unverified": []})
    a = scoreline.answer(root, tests=True, wait=True)
    assert a["state"] == "fresh"
    assert "each row's own test was run" in a["text"]


# ---------- stale ----------

def test_a_run_that_fails_reports_the_dated_figure_as_not_fresh(tmp_path):
    root = fake_tree(tmp_path, code=1, err="Traceback: no matrix")
    a = scoreline.answer(root, wait=True)
    assert a["state"] == "stale"
    assert "did not run" in a["text"] and "no matrix" in a["text"]
    assert "41.0 out of 100" in a["text"]
    assert "2026-12-01" in a["text"]        # the date it was produced
    assert "not fresh" in a["text"]


def test_a_run_that_cannot_start_is_stale_too(tmp_path):
    root = fake_tree(tmp_path)
    import os
    os.remove(os.path.join(root, "backend", "scripts", "score_audit.py"))
    a = scoreline.answer(root, wait=True)
    assert a["state"] == "stale"
    assert "not fresh" in a["text"]


def test_no_run_and_no_document_gives_no_score(tmp_path):
    root = fake_tree(tmp_path, code=1, matrix="no figure in this file\n")
    a = scoreline.answer(root, wait=True)
    assert a["state"] == "unknown"
    assert "no score to give" in a["text"]


# ---------- mismatch ----------

def test_a_stored_figure_that_disagrees_is_reported_as_a_mismatch(tmp_path):
    root = fake_tree(tmp_path, out={"audited": {"score": 44.5, "scored": 100,
                                                "weight": 210, "skipped": []},
                                    "unverified": [{"row": "2"}]})
    a = scoreline.answer(root, wait=True)
    assert a["state"] == "mismatch"
    assert "41.0" in a["text"] and "44.5" in a["text"]
    assert "left it in place" in a["text"]      # not silently rewritten
    # and the document is untouched: the next reader sees the same mismatch
    assert "41.0" in open(root + "/docs/COMPARISON.md").read()


# ---------- the guard ----------

def test_a_fresh_figure_is_left_alone():
    fresh = {"ok": True, "score": 43.0}
    reply = "Stick scores 43.0 out of 100."
    assert scoreline.guard(reply, fresh, None) == reply


def test_a_stored_figure_gets_the_date_it_was_produced():
    old = {"score": 43.0, "date": "2026-12-16"}
    out = scoreline.guard("Stick scores 43 out of 100.", None, old)
    assert "2026-12-16" in out and "not fresh" in out
    # already dated: nothing to add
    assert scoreline.guard(out, None, old) == out


def test_a_figure_no_run_produced_is_replaced_by_one_that_was():
    old = {"score": 43.0, "date": "2026-12-16"}
    out = scoreline.guard("It scores 58.4 out of 100.", None, old)
    assert "58.4" not in out
    assert "43.0 out of 100" in out and "not from a run" in out


def test_a_figure_with_nothing_behind_it_is_refused():
    out = scoreline.guard("We score 71 out of 100.", None, None)
    assert "71" not in out
    assert "no score to give" in out


def test_a_reply_with_no_score_is_untouched():
    reply = "The audit lives in backend/scripts/score_audit.py."
    assert scoreline.guard(reply, None, None) == reply


def test_the_guard_leaves_a_reply_alone_when_there_is_no_reply():
    assert scoreline.guard("", None, None) == ""


# ---------- the transcripts ----------

def _front(script, tmp_path):
    app, srv = make_app(tmp_path, script)
    app.cfg.burst_debounce = 0.0
    return app, srv


def test_he_asks_for_the_score_and_gets_an_answer_that_knows_its_age(tmp_path):
    """Input: "how does the project score?" Pass: the turn answers promptly
    with the figure the matrix carries and the date it was audited, and says a
    run is going - because a full run takes over two minutes and cannot be
    what a turn waits on (main 12-17). The run's own numbers arrive on a later
    ask, which test_the_answer_arrives_before_the_audit_does covers."""
    script = {"front": [
        {"tool_calls": [("project_score", {})]},
        {"content": f"Stick scores {scoreline.stored()['score']:.1f} out of "
                    "100 against the best of the field."}],
        "memory": [], "supersede": []}
    app, srv = _front(script, tmp_path)

    t0 = time.time()
    async def go():
        await app._front_turn("how does the project score?", None, 1)
    run(asyncio.wait_for(go(), timeout=60))
    took = time.time() - t0
    texts = [t for k, t in app.tg.sent if k == "text"]
    srv.stop()
    assert took < 20, f"the turn waited {took:.1f}s on the audit"
    assert texts, "no reply"
    # the dated figure, said with its date, and no claim of a fresh run
    assert f'{scoreline.stored()["score"]:.1f}' in texts[-1]
    assert scoreline.stored()["date"] in texts[-1], texts[-1]
    assert scoreline.fresh_run(app.store) is None, "claimed a run that did not land"


def test_the_run_fails_and_he_is_told_the_number_is_stale(tmp_path,
                                                         monkeypatch):
    """Input: the same question, with the audit unable to run. Pass: the
    reply says the figure is from the audit dated 2026-12-16 and is not
    fresh, rather than quoting it as current."""
    def boom(*a, **k):
        return {"ok": False, "error": "the audit ran past 120 seconds"}
    monkeypatch.setattr(scoreline, "run", boom)
    script = {"front": [
        {"tool_calls": [("project_score", {})]},
        {"content": "Stick scores 43 out of 100 against the best of the "
                    "field."}],
        "memory": [], "supersede": []}
    app, srv = _front(script, tmp_path)

    async def go():
        await app._front_turn("how does the project score?", None, 1)
    run(asyncio.wait_for(go(), timeout=60))
    texts = [t for k, t in app.tg.sent if k == "text"]
    srv.stop()
    assert texts, "no reply"
    assert scoreline.stored()["date"] in texts[-1], texts[-1]
    assert "not fresh" in texts[-1], texts[-1]


# ---------- a delegated report ----------

_STALE_REPORT = ("The project scores 52 out of 100: 120 of 130 rows scored, "
                 "weight 240, 12 unverifiable.")


def test_a_report_with_a_stale_figure_and_counts_is_corrected():
    old = {"score": 43.0, "date": "2026-12-16", "scored": 108, "weight": 227}
    out = scoreline.guard(_STALE_REPORT, None, old)
    assert "52" not in out and "240" not in out and "120 of 130" not in out
    assert "43.0 out of 100" in out      # the figure this test passed in
    assert "108 rows scored" in out and "weight 227" in out
    # the count the stored record does not carry is named, not invented
    assert "12 unverifiable" not in out
    assert "or the unverifiable count" in out
    assert "not fresh" in out and "2026-12-16" in out


def test_a_report_with_a_fresh_run_uses_that_runs_counts():
    fresh = {"ok": True, "score": 43.0, "scored": 108, "rows": 129,
             "unverified": 67, "weight": 227, "at": "2026-12-16 12:41"}
    out = scoreline.guard(_STALE_REPORT, fresh, None)
    assert "43.0 out of 100" in out and "108 of 129 rows" in out
    assert "weight 227" in out and "67 unverifiable" in out
    assert "a run of the audit at 2026-12-16 12:41" in out
    assert "not fresh" not in out


def test_a_report_with_nothing_behind_it_states_no_numbers(tmp_path):
    root = fake_tree(tmp_path, matrix="no figure in this file\n")
    out = scoreline.guard_report(_STALE_REPORT, None, root)
    assert "52" not in out and "240" not in out and "12" not in out
    assert "could not be checked" in out and "no score to give" in out


def test_a_report_about_a_spreadsheet_is_not_touched():
    text = "The sheet has 3 of 5 rows filled and the rest are blank."
    assert scoreline.guard(text, None, None) == text


def test_the_guard_never_invents_a_figure_when_there_is_nothing():
    out = scoreline.guard("We score 71 out of 100 on tool breadth.",
                          None, None)
    assert "71" not in out
    assert "could not be checked" in out


def test_a_worker_reporting_a_stale_score_is_delivered_corrected(tmp_path):
    """Input: a delegated ask whose worker reports the score from the
    document it read. Pass: the line he reads carries the dated figure, the
    rows scored and the weight the stored audit records, and says it is not
    fresh - and none of the worker's own numbers survive."""
    script = {"front": _quiet_front(),
              "worker": [{"content": _STALE_REPORT + "\nSTATUS: DONE"}]}
    app, srv = make_app(tmp_path, script)
    try:
        _drive(app, "research how the project scores and report "
                   "back to me")
        texts = _texts(app)
        last = texts[-1]
        assert "52" not in last and "240" not in last, last
        assert f"{_score()} out of 100" in last, last
        _st = scoreline.stored()
        assert f'{_st["scored"]} rows scored' in last \
            and f'weight {_st["weight"]}' in last, last
        assert scoreline.stored()["date"] in last and "not fresh" in last, last
    finally:
        srv.stop()


# ---------- the exit: cards, progress lines, captions ----------

_STALE_CARD = ("Project score: 52 out of 100, 120 of 130 rows scored, "
               "weight 240, 12 unverifiable. Approve to record it.")


def _app(tmp_path):
    return make_app(tmp_path, {"front": [], "worker": []})


def test_a_card_carrying_a_stale_score_is_corrected(tmp_path):
    app, srv = _app(tmp_path)
    try:
        run(app._say(_STALE_CARD, buttons=[("Approve", "ap:1")]))
    finally:
        srv.stop()
    text = [b for k, b in app.tg.sent if k == "text"][-1]
    assert "52" not in text and "240" not in text, text
    _st = scoreline.stored()
    assert f"{_score()} out of 100" in text \
        and f'{_st["scored"]} rows scored' in text, text
    assert scoreline.stored()["date"] in text and "not fresh" in text, text


def test_a_progress_line_carrying_a_stale_score_is_corrected(tmp_path):
    app, srv = _app(tmp_path)
    try:
        run(app._say("Step 4 of 6: the project scores 52 out of 100 so far."))
    finally:
        srv.stop()
    text = [b for k, b in app.tg.sent if k == "text"][-1]
    assert "52 out of 100" not in text, text
    assert f"{_score()} out of 100" in text and "not fresh" in text, text


def test_a_document_caption_is_checked_too(tmp_path):
    app, srv = _app(tmp_path)
    f = tmp_path / "report.txt"
    f.write_text("x")
    try:
        run(app._say_document(str(f), caption="The score is 52 out of 100."))
    finally:
        srv.stop()
    assert "52 out of 100" not in app.tg.captions[-1], app.tg.captions[-1]
    assert f"{_score()} out of 100" in app.tg.captions[-1]


def test_a_text_with_prices_and_dates_comes_out_byte_for_byte(tmp_path):
    text = ("Fare Rs 4,800 on 2026-12-18, page 12 of 100 of the PDF, 3 of 5 "
            "rows checked, weight 72 kg noted, 41 items in the cart.")
    app, srv = _app(tmp_path)
    try:
        run(app._say(text))
    finally:
        srv.stop()
    assert [b for k, b in app.tg.sent if k == "text"][-1] == text

# the board's own headline shape since 12-17: points of a possible weight,
# across scored rows, with the percentage in brackets. The stored figure has
# to take the percentage from that sentence, not the first number in it.
_MATRIX_POINTS_FIRST = (
    "- **122.5 points of a possible 227, across 106 scored rows** (score 54.0 "
    "out of 100; audited 2026-12-16 against `main`).\n")


def test_the_stored_figure_is_the_percentage_not_the_points(tmp_path):
    """The sentence he would read said the project scores 122.5 out of 100.

    `stored()` took the first number in the headline, which is the points
    total, so the stale reply quoted points as a score and the mismatch
    branch fired on every run against the real board. Points and weight are
    kept beside the percentage so the division can be checked.
    """
    root = fake_tree(tmp_path, matrix=_MATRIX_POINTS_FIRST)
    got = scoreline.stored(root)
    assert got["score"] == 54.0, got
    assert got["points"] == 122.5 and got["weight"] == 227, got
    assert got["scored"] == 106, got


def test_a_run_that_passes_its_cap_says_stale_and_quotes_the_percentage(tmp_path):
    """A cap that trips must be reported as a cap, with a real percentage.

    The old test asserted state == "fresh" against the real script, so the
    answer was decided by how fast the box was. Driving the cap with an
    injected timeout makes the assertion about behaviour rather than speed.
    """
    root = fake_tree(tmp_path, matrix=_MATRIX_POINTS_FIRST)
    script = os.path.join(root, "backend", "scripts", "score_audit.py")
    with open(script, "w", encoding="utf-8") as fh:
        fh.write("import time\ntime.sleep(30)\n")
    # the answer itself never waits (main 12-17): the cap is driven, then the
    # run is collected, and the state it produces is what is asserted
    got = scoreline.answer(repo=root, timeout=1, wait=True)
    assert got["state"] == "stale", got
    assert "did not run" in got["text"]
    assert "54.0 out of 100" in got["text"], got["text"]
    assert "122.5 out of 100" not in got["text"], got["text"]


# ---------- what a run leaves behind ----------

@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="reads /proc")
def test_a_run_past_its_cap_leaves_nothing_running(tmp_path):
    """Input: a score ask whose audit outlasts the cap and has started a
    helper of its own, as the real audit starts a pytest per row. Pass: the
    answer says the run did not finish, and neither the audit nor its helper
    is still running. Before 12-19 the cap killed the audit alone and the
    helper ran on with nobody waiting for it."""
    root, pids = _holding_tree(tmp_path)
    audit = helper = None
    try:
        got = scoreline.answer(repo=root, timeout=2, wait=True)
        audit, helper = _pids(pids)
        assert got["state"] == "stale" and "ran past 2 seconds" in got["text"], got
        assert _gone(audit, helper), \
            f"left running after the cap: audit {_alive(audit)}, helper {_alive(helper)}"
    finally:
        if audit:
            _kill(audit, helper)


@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="reads /proc")
def test_stopping_a_run_ends_it_and_records_nothing(tmp_path):
    """Input: a run going in the background when the agent stops. Pass: stop()
    ends the audit and its helper, and the next answer is the dated figure,
    not "the audit did not run" - a run ended on purpose says nothing about
    the tree."""
    root, pids = _holding_tree(tmp_path)
    audit = helper = None
    try:
        a = scoreline.answer(repo=root)
        assert a["state"] == "stale" and "going now" in a["text"], a["text"]
        audit, helper = _pids(pids)
        assert scoreline.stop(root) is True
        assert _gone(audit, helper), \
            f"left running after stop: audit {_alive(audit)}, helper {_alive(helper)}"
        assert scoreline.last_failure(root) is None
        assert scoreline.last_run(root) is None
        assert scoreline.stop(root) is False        # nothing left to stop
    finally:
        if audit:
            _kill(audit, helper)
