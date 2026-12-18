"""Every ask ends in a message to the owner, and a vague ask asks what the
thing is instead of scanning for it.

Two live defects on e5a9676, each proven with per-ask logs (REG-177,
REG-178):
- "tidy things up" and "what is taking up the most space across all my
  folders" ended with the task row parked/interrupted, delivered=0, and
  nothing in history after the user's line.
- "shift my evening thing to tomorrow evening" acked twice and went silent,
  with the row reading "#1 interrupted" while the worker kept stepping: the
  worker's own process booted the app class, whose stale sweep parks every
  running task, its own included.
- "move my thing to tomorrow" ran find /data and ls -la /data, and the
  folder ask tried list_files "/" and "/sdcard", before failing.
- "order the usual" answered with a retry offer instead of the question
  that would let it succeed.
"""

import asyncio
import json
import time
from datetime import datetime

import pytest

from clockpin import IST, pin_both
from test_core import FakeTG, make_app, run
from solus import agent as agent_mod
from solus.agent import Solus


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def _rows(app):
    """What the composer wrote into memory: the row a vague subject must
    never leave behind."""
    return [r["text"] for r in app.store.db.execute(
        "SELECT text FROM memory ORDER BY id")]


def _park(store, tid, status="interrupted", ago=60):
    store.db.execute(
        "UPDATE tasks SET status=?, finished=? WHERE id=?",
        (status, time.time() - ago, tid))
    store.db.commit()


# ---------------------------------------------------------------- the child

def test_a_worker_process_does_not_park_the_task_it_runs(tmp_path):
    """workerd builds the app class to run one worker loop. Its stale sweep
    marked the running task interrupted 21 s after boot while the worker
    kept stepping (live 12-10). The child never sweeps."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("Tidy up", "tidy things up", origin_msg=1)
    app.store.db.execute("UPDATE tasks SET status='running' WHERE id=?",
                         (tid,))
    app.store.db.commit()
    Solus(app.cfg, app.store, app.llm, FakeTG(), worker_child=True)
    assert app.store.task_get(tid)["status"] == "running"
    srv.stop()


def test_the_app_still_sweeps_stale_running_tasks(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("Tidy up", "tidy things up", origin_msg=1)
    app.store.db.execute("UPDATE tasks SET status='running' WHERE id=?",
                         (tid,))
    app.store.db.commit()
    Solus(app.cfg, app.store, app.llm, FakeTG())
    assert app.store.task_get(tid)["status"] == "interrupted"
    srv.stop()


# ------------------------------------------------------- the reply guarantee

def test_an_interrupted_task_with_no_reply_gets_one(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("Storage usage across folder",
                                "what is taking up the most space",
                                origin_msg=7)
    _park(app.store, tid)
    assert run(app._silence_sweep()) == 1
    texts = _texts(app)
    assert texts, "an interrupted ask must still be answered"
    assert "interrupted" in texts[0] and "retry" in texts[0].lower()
    assert app.store.task_get(tid)["delivered"] == 1
    assert run(app._silence_sweep()) == 0, "one ask, one message"
    srv.stop()


def test_an_interrupted_task_with_a_checkpoint_is_picked_up_again(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("Tidy up overview", "tidy the notes folder",
                                origin_msg=8)
    # the checkpoint as the worker writes it: a structure with fields. A bare
    # tree is refused now - see test_resume_refuses_bad_checkpoint.py - so a
    # sweep test that wants a resume has to hand over a real one.
    from solus import checkpoint as _ckpt
    app.store.kv_set(f"task_ckpt_{tid}",
                     json.dumps(_ckpt.build(tid, [{"role": "user",
                                                   "content": "x"}])))
    _park(app.store, tid)
    started = []
    app._start_worker = lambda *a, **k: started.append(a)
    run(app._silence_sweep())
    assert started and started[0][0] == tid
    assert "picked it up" in _texts(app)[0].lower()
    assert app.store.task_get(tid)["status"] == "running"
    srv.stop()


def test_a_failed_task_that_was_delivered_is_not_spoken_for_again(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("Order the usual", "order the usual",
                                origin_msg=9)
    app.store.task_finish(tid, "failed", "couldn't finish", [])
    app.store.task_mark_delivered(tid)
    assert run(app._silence_sweep()) == 0
    assert not _texts(app)
    srv.stop()


def test_a_scheduled_task_with_no_origin_is_not_a_silent_ask(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("Nightly check", "check the thing", None)
    _park(app.store, tid)
    assert run(app._silence_sweep()) == 0
    assert not _texts(app)
    srv.stop()


def test_a_worker_that_raises_still_answers(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})

    async def boom(*a, **k):
        raise RuntimeError("kaboom")
    app._worker_run = boom

    async def go():
        tid = app.store.task_create("Tidy up", "tidy things up",
                                    origin_msg=3)
        await app._worker(tid, "Tidy up", "tidy things up")
        res = app.results.get_nowait()
        await app._deliver(res)
        return tid

    tid = run(asyncio.wait_for(go(), 30))
    texts = _texts(app)
    assert texts, "a crashed worker must not leave the ask unanswered"
    assert "stopped before it could answer" in texts[0]
    assert app.store.task_get(tid)["delivered"] == 1
    srv.stop()


def test_a_worker_that_is_cancelled_still_answers(tmp_path):
    """A cancel writes no row by itself: the worker is gone and the row is
    left running. The sweep is what answers for it, so the reply does not
    depend on the worker finishing."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})

    async def hang(*a, **k):
        await asyncio.sleep(30)
    app._worker_run = hang

    async def go():
        tid = app.store.task_create("Storage usage", "what is taking up "
                                    "the most space", origin_msg=4)
        w = asyncio.ensure_future(app._worker(tid, "Storage usage",
                                              "what is taking up the most "
                                              "space"))
        await asyncio.sleep(0.05)
        w.cancel()
        try:
            await w
        except asyncio.CancelledError:
            pass
        return tid

    tid = run(asyncio.wait_for(go(), 30))
    assert app.store.task_get(tid)["status"] == "running"
    assert not _texts(app), "a cancel is not a message"
    # nothing is stepping the row any more: the sweep answers for it
    app.store.db.execute("UPDATE tasks SET created=? WHERE id=?",
                         (time.time() - 600, tid))
    app.store.db.commit()
    assert run(app._silence_sweep()) == 1
    assert _texts(app) and "interrupted" in _texts(app)[0]
    assert app.store.task_get(tid)["status"] == "interrupted"
    assert app.store.task_get(tid)["delivered"] == 1
    srv.stop()


def test_a_live_worker_is_never_spoken_for(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})

    async def hang(*a, **k):
        await asyncio.sleep(30)
    app._worker_run = hang

    async def go():
        tid = app.store.task_create("Storage usage", "count the files",
                                    origin_msg=6)
        app.store.db.execute("UPDATE tasks SET created=? WHERE id=?",
                             (time.time() - 600, tid))
        app.store.db.commit()
        w = asyncio.ensure_future(app._worker(tid, "Storage usage",
                                              "count the files"))
        app.workers[tid] = w
        await asyncio.sleep(0.05)
        assert await app._silence_sweep() == 0
        assert not _texts(app)
        w.cancel()
        try:
            await w
        except asyncio.CancelledError:
            pass
        return tid

    run(asyncio.wait_for(go(), 30))
    srv.stop()


def test_an_owner_stop_is_not_a_reply(tmp_path):
    """Stopping a task is the owner's own action: it needs no message."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})

    async def hang(*a, **k):
        await asyncio.sleep(30)
    app._worker_run = hang

    async def go():
        tid = app.store.task_create("Storage usage", "count the files",
                                    origin_msg=5)
        w = asyncio.ensure_future(app._worker(tid, "Storage usage",
                                              "count the files"))
        await asyncio.sleep(0.05)
        app.store.task_finish(tid, "cancelled", "stopped by owner", [])
        w.cancel()
        try:
            await w
        except asyncio.CancelledError:
            pass
        return tid

    tid = run(asyncio.wait_for(go(), 30))
    assert not _texts(app)
    assert app.store.task_get(tid)["delivered"] == 0
    srv.stop()


# ------------------------------------------------------------- vague asks

VAGUE = [
    ("move my thing to tomorrow", "What is it you want moved to tomorrow"),
    ("shift my evening thing to tomorrow evening",
     "What is it you want moved to tomorrow evening"),
    ("tidy things up", "Which folder or area should I tidy"),
    ("order the usual", "What's the usual"),
]


@pytest.mark.parametrize("ask,question", VAGUE)
def test_a_vague_ask_asks_what_the_thing_is(tmp_path, ask, question):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}],
                                   "worker": []})
    run(asyncio.wait_for(app.handle({"text": ask, "message_id": 5}), 30))
    texts = _texts(app)
    assert texts and texts[0].startswith(question), texts
    assert app.store.tasks() == [], "no task, so nothing can scan for it"
    assert srv.requests == [], "the model is not asked to guess either"
    assert _rows(app) == [], "and no row named after a thing he never named"
    srv.stop()


# THE LINE, IN THE SENTENCES THAT DREW IT (12-18). The question is not "is
# the noun general": "the shoot", "the meeting" and "the rent" are all general
# and all store, because each names a KIND of thing and a kind is a key he can
# say again. The question is whether any word in the subject names a kind at
# all. "my evening thing" is a placeholder with a clock word on it, and the
# composer invented the name it stored for it.
NAMED_SUBJECTS = [
    "the shoot",                  # the composer's own sentence
    "tablecraft shoot",           # the 12-16 decision: a move is a fact
    "the meeting",                # REGRESSIONS 12-09: "the board meeting is
                                  # on monday", then "the meeting is on
                                  # tuesday" - a subject he uses, and a key
                                  # the supersede rule is built on
    "the meeting with the landlord",
    "dinner with sam and priya",
    "the dentist appointment",
    "the rent for the flats",
    "my flight to Delhi",
    "the plumber is coming",
    "evening thing for the tablecraft shoot",   # the ask decides the phrase
]
PLACEHOLDER_SUBJECTS = [
    "evening thing",              # the live defect
    "the evening thing",
    "my thing",
    "stuff",
    "the usual",
    "the other thing",            # a descriptor picks out nothing
    "the big thing",
]


def test_the_line_between_a_name_and_a_placeholder():
    """A proper name or a kind of thing is a subject the composer stores; a
    bare placeholder with nothing else naming a thing is one it asks about.

    Fails both ways: widening the placeholder set to a kind word turns the
    named sentences into questions ("which shoot?"), and dropping the check
    turns "the evening thing" back into a row under a name he never gave."""
    from solus.agent import _day_subject_names_nothing
    for subj in NAMED_SUBJECTS:
        assert _day_subject_names_nothing(subj) is False, subj
    for subj in PLACEHOLDER_SUBJECTS:
        assert _day_subject_names_nothing(subj) is True, subj


def test_a_named_day_subject_still_stores(tmp_path):
    """The line holds on the real path, not only in the predicate: the
    sentence the 12-16 decision was made for keeps its row and its note."""
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}],
                                   "worker": []})
    run(asyncio.wait_for(app.handle(
        {"text": "move the tablecraft shoot to monday", "message_id": 5}), 30))
    texts = _texts(app)
    assert texts and texts[0].startswith("Noted - the tablecraft shoot is on")
    assert len(_rows(app)) == 1 and "tablecraft shoot" in _rows(app)[0], \
        _rows(app)
    srv.stop()


def test_a_placeholder_in_a_statement_asks_which_thing(tmp_path):
    """The composer's commonest shape: a statement, not a move. "the evening
    thing is on friday" asked nothing either and stored the invented name.

    Fails when the guard is dropped: the reply is "Noted - the evening thing
    is on Friday ..." and the row is written."""
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}],
                                   "worker": []})
    run(asyncio.wait_for(app.handle(
        {"text": "the evening thing is on friday", "message_id": 5}), 30))
    texts = _texts(app)
    assert texts and texts[0].startswith("What is it that's on friday"), texts
    assert _rows(app) == [], _rows(app)
    assert srv.requests == [], "the model is not asked to guess either"
    srv.stop()


def test_a_placeholder_clause_does_not_swallow_the_clause_beside_it(
        tmp_path, monkeypatch):
    """Two clauses, one vague: the fact is stored and the question is asked
    about the other one, in its own words. Neither clause may answer for
    both - a row dropped because the sentence also asked is the silence this
    lane exists to end, and a question naming both clauses is one he cannot
    answer."""
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}],
                                   "worker": []})
    # THE EXPECTATION IS A CALENDAR DATE, SO THE CLOCK IS PINNED (12-19).
    # "saturday" said on a Saturday resolves to the next one, so the row read
    # "Saturday 26 Dec 2026" the first time this ran on a Saturday: the date
    # in the assertion was a fact about the day it was written. Pinned to a
    # Friday, the next Saturday is the 19th and the expectation is stable.
    pin_both(monkeypatch, app, datetime(2026, 12, 18, 10, 0, tzinfo=IST))
    run(asyncio.wait_for(app.handle(
        {"text": "move my evening thing to friday, and the shoot is on "
                 "saturday", "message_id": 5}), 30))
    out = _texts(app)[0]
    assert "the shoot is on Saturday" in out, out
    assert "What is it you want moved to friday" in out, out
    assert "shoot is on saturday?" not in out, out
    assert _rows(app) == ["the shoot is on Saturday 19 Dec 2026"], _rows(app)
    srv.stop()


def test_a_named_object_is_not_a_missing_referent():
    from solus.agent import _missing_referent
    for ask in ("move the flight report to tomorrow",
                "delete the build folder to free up space",
                "scan my home folder for any notes.txt files",
                "clear out my working folder completely so I start fresh",
                "look in my reports folder for pdfs",
                "write today's date into notes.txt in my working folder",
                "how many files are on this device altogether",
                "remind me friday 8am to check the challan"):
        assert _missing_referent(ask) is None, ask
    for ask in ("move my thing to tomorrow", "tidy things up",
                "order the usual", "shift my evening thing"):
        assert _missing_referent(ask), ask


def test_a_named_object_anywhere_beats_the_vague_word():
    """The vague word is the referent only when the ask names nothing else
    besides the verb and a time word. A noun anywhere in it is what the ask
    is about, so it searches rather than asking (live 12-10, B-51)."""
    from solus.agent import _missing_referent
    for ask in ("find the solus agent android thing",
                "find my stuff in the garage",
                "order the usual coffee beans",
                "tidy things up in downloads"):
        assert _missing_referent(ask) is None, ask
    for ask in ("move my thing to tomorrow", "shift my evening thing",
                "tidy things up", "order the usual",
                "delete the other one", "move that one to friday"):
        assert _missing_referent(ask), ask


def test_the_delegate_tool_refuses_a_vague_ask(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app._current_msg_id = 9
    tok = agent_mod._TURN_TEXT.set("order the usual")
    try:
        out = run(app._front_tool({"function": {
            "name": "delegate_task",
            "arguments": json.dumps({"title": "Order the usual",
                                     "brief": "order the usual"})}}))
    finally:
        agent_mod._TURN_TEXT.reset(tok)
    assert "asked what it is" in out
    assert app.store.tasks() == []
    assert _texts(app) and "What's the usual" in _texts(app)[0]
    srv.stop()


def test_a_worker_started_on_a_vague_ask_asks_instead_of_scanning(tmp_path):
    """Backstop: a task created by a path the front gate does not cover
    still asks, and never reaches a tool."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    ran = []
    from solus import tools as T
    saved = dict(T._IMPLS)

    def spy(name, *a, **k):
        ran.append(name)
        raise AssertionError("no tool may run for a vague ask")
    T._IMPLS["shell"] = spy
    T._IMPLS["list_files"] = spy
    try:
        async def go():
            tid = app.store.task_create("Tidy up overview", "tidy things up",
                                        origin_msg=11)
            app.store.kv_set("origin_text",
                             json.dumps({str(tid): "tidy things up"}))
            await app._worker_run(tid, "Tidy up overview", "tidy things up")
            return tid
        tid = run(asyncio.wait_for(go(), 30))
    finally:
        T._IMPLS.clear()
        T._IMPLS.update(saved)
    assert ran == []
    row = app.store.task_get(tid)
    assert row["status"] == "failed"
    res = app.results.get_nowait()
    assert "Which folder or area should I tidy" in res["text"]
    assert srv.requests == []
    srv.stop()


def test_a_missing_referent_failure_asks_for_the_referent(tmp_path):
    """The retry-shaped non-answer: "I do not know what \"the usual\"
    refers to ... say the word and I'll try it again" is an offer to repeat
    the failure. The reply is the question that asks for the referent."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("Order the usual", "order the usual",
                                origin_msg=12)
    app.store.kv_set("origin_text", json.dumps({str(tid): "order the usual"}))
    shrug = ('That one failed: I do not know what "the usual" refers to, as '
             'no context or list of usual items was provided. Say the word '
             "and I'll try it again.")
    app.store.task_finish(tid, "failed", shrug, [])
    run(app._deliver({"task_id": tid, "ok": False, "text": shrug,
                      "files": []}))
    texts = _texts(app)
    assert texts, texts
    assert texts[0].startswith('What do you mean by "the usual"?'), texts
    assert "try it again" not in texts[0].lower()
    assert app.store.task_get(tid)["delivered"] == 1
    srv.stop()


def test_a_plain_failure_keeps_its_retry_offer(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("Build the report", "build the report",
                                origin_msg=13)
    app.store.task_finish(tid, "failed", "the renderer crashed", [])
    run(app._deliver({"task_id": tid, "ok": False,
                      "text": "the renderer crashed", "files": []}))
    texts = _texts(app)
    assert texts and "try it again" in texts[0].lower(), texts
    srv.stop()


def test_a_report_with_a_traced_flight_is_never_called_no_answer(tmp_path):
    """REG-232 (live 12-10): the worker wrote a 722-character report - one
    flight traced with times and fare, the rest not verifiable, each
    rejection named with its field and reason - and the front delivered
    "That one produced no document and no answer." Its own first clause was
    contradicted by the report it was summarising. A report that ended
    without an error is the answer, so it goes as it stands; the one fact it
    cannot carry, that no document came with it, is said beside it."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("find flights", "find flights",
                                origin_msg=21)
    report = (
        "Read the airline page for Pune to Delhi on 12 December. One flight "
        "traced: IndiGo 6E-672, departs 00:10, arrives 02:15, duration 2h 5m, "
        "non-stop, fare Rs 5,499. The rest of the page could not be verified: "
        "6E-6671 has no fare on the page, so the fare cell is empty and the "
        "row is refused for the field fare; AI-2404 shows two departure times "
        "in one row, so its times are refused for the field departure; UK-995 "
        "names an aircraft the page does not state, so the aircraft cell is "
        "removed and the row stands on its sourced fields. No document was "
        "built because fewer than three rows were accepted and the page's own "
        "count could not be reached.")
    assert 400 < len(report) < 900, len(report)
    app.store.task_finish(tid, "failed", report, [])
    run(app._deliver({"task_id": tid, "ok": False, "text": report,
                      "files": []}))
    texts = _texts(app)
    assert texts, texts
    out = texts[0]
    assert "no answer" not in out.lower(), out
    assert "6E-672" in out and "00:10" in out, out
    assert "5,499" in out, out
    assert "no document" in out.lower(), out
    srv.stop()


def test_the_question_names_the_ask_it_belongs_to():
    from solus.agent import _referent_question
    assert _referent_question("order the usual").startswith("What's the usual")
    assert "moved to tomorrow" in _referent_question("move my thing to tomorrow")
    assert "tidy" in _referent_question("tidy things up")


# ---------------------------------------------------------------- ask routing
# The rules live in docs/ASK-ROUTING-RULES.md. Each test here pins one rule
# where it decides, and fails when that decision is reverted.

def _run_ask(app, text, timeout=90):
    """Drive one real message through handle() until its task settles."""
    async def go():
        delivery = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": text, "message_id": 1})
            for _ in range(400):
                rows = app.store.tasks()
                if rows and rows[0]["status"] in ("done", "failed"):
                    break
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.5)
        finally:
            delivery.cancel()
    run(asyncio.wait_for(go(), timeout=timeout))


def test_r1_text_answer_is_the_result_when_no_document_was_built(tmp_path):
    """R1, second face: the worker answers in text and never calls the pdf
    tool. The words are the result; the ask must not end failed with "no pdf
    was produced" after a good answer.

    Fails when the fallback's raw "does the ask contain the word pdf" test is
    reverted: "not a pdf" carries the word, so the answer is thrown away."""
    # no front lane: this test drives the worker's answer through _run_ask,
    # which builds the task directly - the scripted delegate step was never
    # entered
    script = {
        # no web_search in this script: the test is about a text answer
        # being the result when no document is built, and a live search that
        # comes back weak (this box has no usable network) trips the
        # weak-search guard, which then replaces the answer with "I couldn't
        # find a reliable answer".  That guard has its own tests; here it
        # would only measure the network.
        "worker": [
        {"content": "Free tiers: OpenRouter free models, Gemini free tier, "
                    "Groq free tier. Shortest path: OpenRouter."},
        {"content": "Free tiers: OpenRouter free models, Gemini free tier, "
                    "Groq free tier. Shortest path: OpenRouter."},
        {"content": "Free tiers: OpenRouter free models, Gemini free tier, "
                    "Groq free tier. Shortest path: OpenRouter."}]}
    app, srv = make_app(tmp_path, script)
    _run_ask(app, "compare free LLM providers, in text, not a pdf")

    row = app.store.task_get(app.store.tasks()[0]["id"])
    assert row["status"] == "done", row
    texts = _texts(app)
    assert any("OpenRouter" in str(t) for t in texts), texts
    assert not any("no pdf was produced" in str(t) for t in texts), texts
    assert not list(tmp_path.rglob("*.pdf")), list(tmp_path.rglob("*.pdf"))
    srv.stop()


def test_r4_delivery_decision_reads_his_words_not_the_fronts_brief(tmp_path):
    """R4 at the delivery decision: the brief says "make a pdf report", he
    said "in text, not a pdf". Nothing is built from the answer.

    Fails when _assemble_deliverables goes back to row["brief"]: the brief's
    "pdf" wins, _document_from_answer builds one and it is delivered."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    ask = "compare free LLM providers, in text, not a pdf"
    tid = app.store.task_create("Free LLM providers report",
                                "make a pdf report comparing free LLM "
                                "providers", origin_msg=1)
    app.store.kv_set("origin_text", json.dumps({str(tid): ask}))
    kept = app._assemble_deliverables(
        tid, {"ok": True, "files": [],
              "text": "Free tiers: OpenRouter free models, Gemini free tier, "
                      "Groq free tier. Shortest path: OpenRouter."})
    assert [f for f in kept if str(f).lower().endswith(".pdf")] == [], kept
    assert not list(tmp_path.rglob("*.pdf")), list(tmp_path.rglob("*.pdf"))
    srv.stop()


@pytest.mark.parametrize("text", [
    "can you sort that thing for tomorrow",
    "could you sort that thing for tomorrow",
    "would you mind sorting that thing for tomorrow",
    "please sort that thing for tomorrow",
    "hey can you tidy my thing up tomorrow",
])
def test_r5_a_polite_prefix_does_not_defeat_the_referent_guard(text):
    """R5: the modal and politeness words a request opens with are not the
    object it names. "can" was read as a named thing, so the polite form
    passed the guard while the same ask without it was caught.

    Fails when _REFERENT_EMPTY loses the modal words: _names_something_else
    reads "can"/"could"/"would" as the object."""
    from solus.agent import _missing_referent
    assert _missing_referent(text), text


def test_r5_concurrent_fast_delegate_asks_the_referent_guard(tmp_path):
    """R5 on the one path that had no guard at all: the concurrent fast
    delegate. A vague ask arriving while a long turn runs must not become a
    job that guesses; it goes to the serial path, which asks.

    Fails when _fast_delegate_nowait loses the guard: _clear_work is True
    for this ask, so it would delegate straight away."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})

    async def go():
        return await app._fast_delegate_nowait(
            {"text": "can you sort that thing for tomorrow",
             "message_id": 1})
    assert run(asyncio.wait_for(go(), 30)) is False
    assert app.store.tasks() == [], app.store.tasks()
    srv.stop()


def test_r8_flight_ask_with_no_origin_never_becomes_a_job(tmp_path,
                                                          monkeypatch):
    """R8: a flight ask with no origin is never delegated. It was held on
    the fast paths only by _clear_work happening to be False, so the rule is
    asserted with that clearance forced true: only the flight guard can stop
    it now.

    Fails when _fast_delegate_nowait loses the flight guard: with the work
    check forced open, the ask becomes a job and the worker invents a route."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    monkeypatch.setattr(agent_mod, "_clear_work", lambda _t: True)

    async def go():
        return await app._fast_delegate_nowait(
            {"text": "book me a flight to delhi tomorrow",
             "message_id": 1})
    assert run(asyncio.wait_for(go(), 30)) is False
    assert app.store.tasks() == [], app.store.tasks()
    srv.stop()


def test_a_stop_line_never_replaces_a_report_with_substance(tmp_path):
    """Live 12-10: a 1,184-character report naming a refusal id and four
    refused rows reached him as 106 characters - "I was unable to generate
    the PDF comparison document. Say the word and I'll try it again." - on
    a run whose record also held a stop line. A stop line says the run
    ended; it never says what the run found, so it is said beside the
    report, and only when the report does not already say it."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("compare fares", "compare fares",
                                origin_msg=31)
    report = (
        "Read the Goibibo page for Pune to Delhi on 12 December. Five rows "
        "were read and all five were refused: refusal r-4471 names the fare "
        "as the field, the page the fare came from as the check, and the fix "
        "as citing that page; r-4472 names the departure of 6E-6671; r-4473 "
        "names the arrival of AI-2404; r-4474 names the fare of UK-995; "
        "r-4475 names the airline of SG-2244. Nothing was built from the "
        "page because the four refusals left one row.")
    assert len(report) > 400, len(report)
    app.store.kv_set(f"task_stop:{tid}", "It ran out of steps before it "
                                        "could build the document.")
    app.store.task_finish(tid, "failed", report, [])
    run(app._deliver({"task_id": tid, "ok": False, "text": report,
                      "files": []}))
    texts = _texts(app)
    assert texts, texts
    out = texts[0]
    assert "r-4471" in out, out
    assert "five" in out.lower(), out
    assert "Say the word and I'll try it again" not in out, out
    # the stop line is said beside the report, in its own words
    assert "ran out of steps" in out.lower(), out
    srv.stop()


def test_the_message_describes_the_document_from_its_own_rows(tmp_path):
    """Live 12-10: a six-row document went out under a message that said five
    flights and named a flight the kept page does not carry, because the
    message was the worker's prose whenever no pdf happened to be in that
    payload's file list. The document's record decides what the message says
    about the document."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("compare fares", "compare fares",
                                origin_msg=41)
    rows = [{"dep": "00:35", "arr": "02:45", "flight": "6E 2375",
             "airline": "IndiGo", "fare": "5,499",
             "fare_source": "https://www.goibibo.com/f", "span": "x"},
            {"dep": "06:10", "arr": "08:20", "flight": "6E 6671",
             "airline": "IndiGo", "fare": "6,100",
             "fare_source": "https://www.goibibo.com/f", "span": "x"},
            {"dep": "21:35", "arr": "23:55", "flight": "6E 2244",
             "airline": "IndiGo", "fare": "7,250",
             "fare_source": "https://www.goibibo.com/f", "span": "x"}]
    app.store.kv_set(f"doc_rows:{tid}", json.dumps(rows))
    prose = ("Five flights found. Air India AI 2404 leaves at 00:35 and is "
             "the cheapest option on the page.")
    app.store.task_finish(tid, "done", prose, [])
    run(app._deliver({"task_id": tid, "ok": True, "text": prose,
                      "files": []}))
    texts = _texts(app)
    assert texts, texts
    out = texts[0]
    assert "AI 2404" not in out, out
    assert "3 flights" in out, out
    srv.stop()


def test_a_run_that_produced_nothing_says_why(tmp_path):
    """Silence is fixed; a bare "no answer and no file" is still a shrug.
    The record usually holds the reason, and it goes in the message."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("Storage usage across folder",
                                "what is taking up the most space",
                                origin_msg=21)
    app.store.task_event_add(
        tid, "tool", "shell", False,
        "du -sh /data -> error: permission denied on /data/Android")
    app.store.task_finish(tid, "done", "", [])
    app.store.kv_set(f"empty_bounce:{tid}", "1")     # the bounce already ran
    run(app._deliver({"task_id": tid, "ok": True, "text": "", "files": []}))
    texts = _texts(app)
    assert texts, texts
    assert "Its last step said:" in texts[0], texts
    assert "permission denied" in texts[0], texts
    srv.stop()


def test_a_run_with_no_recorded_reason_does_not_invent_one(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("Storage usage", "count the files",
                                origin_msg=22)
    app.store.task_finish(tid, "done", "", [])
    app.store.kv_set(f"empty_bounce:{tid}", "1")
    run(app._deliver({"task_id": tid, "ok": True, "text": "", "files": []}))
    texts = _texts(app)
    assert texts and "Its last step said:" not in texts[0], texts
    assert "no answer and no file" in texts[0]
    srv.stop()


def test_an_interrupted_task_says_why_when_the_record_has_it(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("Tidy up overview", "tidy things up",
                                origin_msg=23)
    app.store.task_event_add(tid, "tool", "list_files", False,
                             "list_files /sdcard -> error: outside the "
                             "data directory")
    _park(app.store, tid)
    run(app._silence_sweep())
    texts = _texts(app)
    assert texts and "interrupted" in texts[0], texts
    assert "Its last step said:" in texts[0] and "outside the data" in texts[0]
    srv.stop()


def test_a_done_row_whose_message_never_went_out_still_reaches_him(tmp_path):
    """The delivery path can raise after the row is written, and nothing
    retries it: the ask ends in silence with its answer sitting in the row.
    The sweep speaks for it, and speaks the answer rather than reporting an
    interruption that never happened."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("Cheapest beans", "find the cheapest beans",
                                origin_msg=11)
    app.store.task_finish(tid, "done", "Blue Tokai at 480 a bag, in stock.",
                          [])
    _park(app.store, tid, status="done", ago=400)
    assert run(app._silence_sweep()) == 1
    texts = _texts(app)
    assert texts, "a done row with no delivery must not stay silent"
    assert "Blue Tokai at 480 a bag" in texts[0]
    assert "interrupted" not in texts[0].lower()
    assert app.store.task_get(tid)["delivered"] == 1
    # and it is spoken once
    assert run(app._silence_sweep()) == 0
    srv.stop()


def test_a_done_row_with_no_answer_says_it_finished_without_one(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("Tidy up", "tidy things up", origin_msg=12)
    app.store.task_finish(tid, "done", "", [])
    _park(app.store, tid, status="done", ago=400)
    assert run(app._silence_sweep()) == 1
    said = _texts(app)[0]
    assert "finished without an answer" in said
    assert "interrupted" not in said.lower()
    srv.stop()


def test_a_long_ack_is_not_an_answer(tmp_path):
    """The empty-delivery bounce sees a blank line and a two-word ack. The
    same nothing written out at length - a promise to do the work - reads as
    an answer and is not one: the row is done and the answer is still owed
    (REG-177)."""
    from solus.agent import _is_ack_only
    assert _is_ack_only(
        "Sure - I'll dig into the folder sizes and get back to you with "
        "the numbers.")
    assert _is_ack_only("Let me look into that and report back.")
    # a run that hands the work to a subagent and stops has not answered:
    # the subagent's own result is the answer, and it arrives separately
    assert _is_ack_only(
        "Delegated the folder audit to a subagent - results will follow.")
    assert _is_ack_only("I've started a worker on that and it will report "
                        "back shortly.")
    # an answer that opens with a promise but carries a figure is an answer
    assert not _is_ack_only("I'll take the 07:25 IndiGo - 4,999 with fees.")
    assert not _is_ack_only("Booked the Blue Tokai beans, arriving tomorrow.")
    assert not _is_ack_only("")

    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("Folder sizes", "what is taking up space",
                                origin_msg=13)
    # the bounce already happened once: this is the second time round
    app.store.kv_set(f"empty_bounce:{tid}", "1")

    async def go():
        await app._deliver({
            "task_id": tid, "ok": True, "files": [],
            "text": "Sure - I'll dig into the folder sizes and get back to "
                    "you with the numbers."})
    run(go())
    said = _texts(app)[0]
    assert "dig into the folder sizes" not in said
    assert "promise to look" in said
    srv.stop()
