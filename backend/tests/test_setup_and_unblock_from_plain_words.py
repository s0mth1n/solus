"""Setup, pairing and the blocked job, in plain words (no-commands E, 12-21).

Solus has no commands (docs/VISION.md); docs/plans/no-commands.md part E is
this file's subject:

- setup is a conversation, so one plain sentence reopens the one question it
  names and nothing else;
- pairing is listed in chat but never approved from chat: approving changes
  who may talk to the box and it happens on the pairing card, where the code
  is tied to the one request it belongs to. The code is never repeated back
  and never logged;
- a blocked job resumes from his own words ("it's in place, carry on")
  instead of the `granted <slug>` keyword the report used to ask him to copy
  out of a sentence. A refusal never resumes it, and a reply that names no
  job is not allowed to choose one.

Every test drives a real app.handle turn, and none of them may enter
Solus._command: the plain path is the path.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_fixes import make_app, run  # noqa: E402
from stick import firstrun  # noqa: E402
from stick.pairing import Pairing  # noqa: E402

OWNER = 424242


def _say(app, text, mid, **kw):
    run(app.handle(dict({"text": text, "message_id": mid}, **kw)))


def _texts(app):
    return [str(b) for k, b in app.tg.sent if k == "text"]


def _no_command(app):
    """The spy the shared rule names: entering _command is the failure."""
    entered = []

    async def spy(*a, **k):
        entered.append(a)
        raise AssertionError("_command was entered by a plain message")

    app._command = spy
    return entered


def _boot(tmp_path, script=()):
    app, srv = make_app(tmp_path, list(script))
    app.cfg._loaded_from = str(tmp_path / "config.yaml")
    return app, srv


def _blocked(app, title, label, why="sign in and download the statement",
             kind="login"):
    """A job that stopped for want of one thing, the way a worker leaves it."""
    tid = app.store.task_create(title, "log in and download the statement")
    app.store.access_missing(tid, kind, label, why=why)
    app.store.task_finish(tid, "blocked", "needs " + label, [])
    return tid


def _need_status(app, tid):
    return app.store.access_manifest(tid)["needs"][0]["status"]


def _task_count(app):
    return app.store.db.execute("SELECT count(*) AS n FROM tasks").fetchone()["n"]


# ---------------- setup: one sentence, one question ------------------------

@pytest.mark.parametrize("words", ["change my timezone",
                                   "my timezone is wrong"])
def test_a_plain_sentence_reopens_only_the_step_it_names(tmp_path, words):
    app, srv = _boot(tmp_path)
    entered = _no_command(app)
    try:
        _say(app, words, 1)
        st = firstrun.load(app.cfg.data_dir)
        assert st.get("repair") is True, st
        assert st.get("repair_ask") == ["timezone"], st
        line = _texts(app)[-1]
        assert "timezone" in line.lower(), line
        # the other four questions are not queued behind it
        assert "What should I call you" not in line, line
        assert "Which model provider" not in line, line
        # and the answer is firstrun's own, so it lands in the config
        _say(app, "Asia/Tokyo", 2)
        assert firstrun.load(app.cfg.data_dir).get("repair") is False
        assert app.cfg.timezone == "Asia/Tokyo"
        assert entered == []
    finally:
        srv.stop()


@pytest.mark.parametrize("words", ["change my quiet hours",
                                   "change my quiet time to 22-6"])
def test_the_quiet_step_alone_reopens_and_takes_its_answer(tmp_path, words):
    app, srv = _boot(tmp_path)
    entered = _no_command(app)
    try:
        if words.endswith("22-6"):
            # said in the same breath: it is the answer, not a question to ask
            _say(app, words, 1)
            st = firstrun.load(app.cfg.data_dir)
            assert st.get("repair") is False, st
            assert (app.cfg.quiet_start, app.cfg.quiet_end) == (22, 6)
        else:
            _say(app, words, 1)
            st = firstrun.load(app.cfg.data_dir)
            assert st.get("repair_ask") == ["quiet"], st
            _say(app, "22-6", 2)
            assert (app.cfg.quiet_start, app.cfg.quiet_end) == (22, 6)
        assert entered == []
    finally:
        srv.stop()


def test_a_non_owner_cannot_reopen_a_setup_step(tmp_path):
    app, srv = _boot(tmp_path)
    app.tg.owner_id = OWNER
    entered = _no_command(app)
    try:
        _say(app, "change my timezone", 1, from_id=777)
        assert "Only my owner" in _texts(app)[-1], _texts(app)
        st = firstrun.load(app.cfg.data_dir)
        assert not st.get("repair"), st
        assert entered == []
    finally:
        srv.stop()


def test_an_ordinary_sentence_about_a_timezone_is_not_setup(tmp_path):
    """The step has to be named as his setting, not as a word in a sentence
    about something else."""
    app, srv = _boot(tmp_path, [{"content": "Which report?"}])
    try:
        _say(app, "change the timezone in that report", 1)
        st = firstrun.load(app.cfg.data_dir)
        assert not st.get("repair"), st
    finally:
        srv.stop()


# ---------------- pairing: listed in chat, approved on the card ------------

def _pairing(tmp_path, app):
    pr = Pairing(str(tmp_path / "telegram_pairing.json"))
    code = pr.request(99, "Eve")
    assert code, "a pending request to list"
    app.tg.pairing = pr
    return pr, code


@pytest.mark.parametrize("words", ["who's waiting to pair",
                                   "any pairing requests"])
def test_listing_who_wants_to_pair_shows_no_code_and_changes_nothing(
        tmp_path, words):
    app, srv = _boot(tmp_path)
    pr, code = _pairing(tmp_path, app)
    before = open(pr.path, "rb").read()
    entered = _no_command(app)
    try:
        _say(app, words, 1)
        line = _texts(app)[-1]
        assert "1 waiting to pair" in line and "Eve" in line, line
        assert code not in line, line
        assert pr.approved() == set()
        assert [r["user"] for r in pr.pending()] == ["99"]
        assert open(pr.path, "rb").read() == before, "listing wrote the file"
        assert entered == []
    finally:
        srv.stop()


@pytest.mark.parametrize("words", ["pair them", "approve the pairing"])
def test_approving_from_chat_changes_nothing_and_points_at_the_card(
        tmp_path, words):
    app, srv = _boot(tmp_path)
    pr, code = _pairing(tmp_path, app)
    before = open(pr.path, "rb").read()
    entered = _no_command(app)
    try:
        _say(app, words, 1)
        line = _texts(app)[-1]
        assert "pairing card" in line, line
        assert pr.approved() == set()
        assert [r["user"] for r in pr.pending()] == ["99"]
        assert open(pr.path, "rb").read() == before
        assert entered == []
    finally:
        srv.stop()


def test_a_code_typed_in_chat_is_not_taken_and_never_appears(tmp_path):
    app, srv = _boot(tmp_path)
    pr, code = _pairing(tmp_path, app)
    before = open(pr.path, "rb").read()
    entered = _no_command(app)
    traces = []
    real = app.trace
    app.trace = lambda ev, **kw: (traces.append((ev, kw)), real(ev, **kw))[1]
    try:
        _say(app, "pair " + code, 1)
        joined = " ".join(_texts(app))
        assert code not in joined, joined
        assert "pairing card" in joined, joined
        assert pr.approved() == set()
        assert open(pr.path, "rb").read() == before
        # and it is not in a trace line either
        assert all(code not in str(kw) for _ev, kw in traces), traces
        assert entered == []
    finally:
        srv.stop()


# ---------------- the blocked job: his words, not a keyword ----------------

def test_the_blocked_report_asks_for_plain_words_not_a_slug(tmp_path):
    app, srv = _boot(tmp_path)
    try:
        tid = _blocked(app, "hdfc statement", "hdfc bank")

        class Ctx:
            files = []
        status, text = app._blocked_worker_result(tid, Ctx(),
                                                  "stuck without the login")
        assert status == "blocked"
        assert "Blocked: I need hdfc bank" in text, text
        assert "granted" not in text.lower(), text
        assert "carry on" in text, text
        assert "paste" in text.lower(), text
    finally:
        srv.stop()


@pytest.mark.parametrize("words", ["it's in place, carry on",
                                   "I've added the login, go ahead"])
def test_a_plain_reply_resumes_the_blocked_job_once(tmp_path, words):
    app, srv = _boot(tmp_path, {"front": [{"content": "ok"}],
                                "worker": [{"content": "statement saved"}]})
    entered = _no_command(app)
    try:
        tid = _blocked(app, "hdfc statement", "hdfc bank")
        _say(app, words, 2)
        assert _need_status(app, tid) == "granted"
        assert any(t.startswith("Resumed:") for t in _texts(app)), _texts(app)
        after_first = _task_count(app)
        # the same words again do not start the job a second time
        _say(app, words, 3)
        assert _task_count(app) == after_first, _texts(app)
        assert sum(t.startswith("Resumed:") for t in _texts(app)) == 1
        assert entered == []
    finally:
        srv.stop()


@pytest.mark.parametrize("words", ["no, don't go ahead with it",
                                   "never mind, don't use it"])
def test_a_refusal_does_not_resume_the_job(tmp_path, words):
    """Both sentences carry the words a grant carries - "go ahead", "use it" -
    which is exactly how a refusal used to resume the job it was refusing."""
    app, srv = _boot(tmp_path, [{"content": "Understood."}])
    try:
        tid = _blocked(app, "hdfc statement", "hdfc bank")
        _say(app, words, 2)
        assert _need_status(app, tid) == "missing"
        assert not any(t.startswith("Resumed:") for t in _texts(app)), \
            _texts(app)
    finally:
        srv.stop()


def test_a_job_missing_two_things_resumes_once_not_twice(tmp_path):
    app, srv = _boot(tmp_path, {"front": [{"content": "ok"}],
                                "worker": [{"content": "dashboard posted"}]})
    try:
        tid = app.store.task_create("sync dashboard",
                                    "pull metrics and post the dashboard")
        app.store.access_missing(tid, "login", "github", why="pull the repo")
        app.store.access_missing(tid, "key", "openrouter", why="render it")
        app.store.task_finish(tid, "blocked", "stuck on both", [])
        before = _task_count(app)
        _say(app, "github and openrouter are both in place", 2)
        assert _task_count(app) == before + 1, _texts(app)
        assert sum(t.startswith("Resumed:") for t in _texts(app)) == 1
    finally:
        srv.stop()


def test_two_waiting_jobs_are_asked_about_never_picked(tmp_path):
    app, srv = _boot(tmp_path)
    entered = _no_command(app)
    try:
        one = _blocked(app, "hdfc statement", "hdfc bank")
        two = _blocked(app, "sync dashboard", "github")
        _say(app, "it's in place", 2)
        line = _texts(app)[-1]
        assert "More than one job" in line, line
        assert "hdfc statement" in line and "sync dashboard" in line, line
        assert _need_status(app, one) == "missing"
        assert _need_status(app, two) == "missing"
        assert not any(t.startswith("Resumed:") for t in _texts(app))
        # and naming the one he means resumes that one, not the newest
        _say(app, "the hdfc one is in place", 3)
        assert _need_status(app, one) == "granted"
        assert _need_status(app, two) == "missing"
        assert entered == []
    finally:
        srv.stop()
