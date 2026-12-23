"""A scheduled check that names no document is a text job (12-21, #388).

THE FIRE TOLD THE GUARD TO FAIL. The scheduled fire appends an instruction of
ours to the job's text ("Answer in plain text. Do not build a PDF unless the
text above asks for one."), and the completion guard asked whether a document
was asked for by reading that whole string. `_NEG_FILE` wants the negation
next to the file word and here "build a" sits between them, so the word "PDF"
inside our own "do not build a PDF" counted as his ask. A job of his saying
"say good morning" was bounced once with a brief telling the worker to build a
PDF, then ended `failed, "no pdf was produced"` - two model calls and a wrong
failure for a one-line sentence.

The fix is the one the codebase already has a convention for: our instruction
goes after a `Scope:` marker, and every reader of "was a document asked for"
reads the ask through `_ask_only`, which cuts at that marker. There is one
reader of the ask instead of six.

Nothing in the repo tested that sentence, which is why it shipped. This file
does: the brief the fire actually builds, the run end to end through the fire
loop, the control that a job which really asks for a PDF still fails without
one, and the reader itself.
"""

import asyncio
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from test_core import make_app, run
from stick.agent import (_ask_only, _doc_ask, _explicit_doc_ask, _wants_file,
                         _wants_pdf, _wants_spreadsheet)

ASK = "say good morning"
#: the instruction the fire appends, kept word for word from agent.py's
#: scheduled fire. It is ours, so it sits behind the Scope marker.
INSTRUCTION = ("Scope: this is a scheduled check. Answer in plain text. "
               "Do not build a PDF unless the text above asks for one.")
BRIEF = ASK + "\n\n" + INSTRUCTION
TITLE = f"Schedule: {ASK[:60]}"
#: 07:30 in his zone: outside the quiet window, so the result is said now
#: rather than held for the start of his day
MORNING = datetime(2026, 12, 21, 7, 30, tzinfo=ZoneInfo("Asia/Kolkata"))


class _NoOrigin:
    """A store with no origin text: a scheduled fire has no owner words for
    the task it starts, which is the case the defect lived in."""

    def kv_get(self, key, default="{}"):
        return default


def _fired(tmp_path, text, worker_steps, limit=600):
    """Fire one due job through the real loop and wait for its run row.

    The harness is `test_schedule_failure_said.py::_loop`'s: a real Store, a
    real row from `schedule_add`, the app from `make_app` with a scripted
    model, and the fire loop driven rather than called. What is NOT stubbed
    here is `_delegate_fresh`: the defect is in the brief the fire builds for
    it, so a stub would test the test.
    """
    script = {"front": [], "worker": worker_steps}
    app, srv = make_app(tmp_path, script)
    app._stopping = False
    app._schedule_runs = set()
    app.cfg.timezone = "Asia/Kolkata"
    app.cfg.quiet_start, app.cfg.quiet_end = 23, 7
    app._local_now = lambda ts=None: MORNING
    app._in_quiet_hours = lambda: False
    app._schedule_config_dead = lambda: False
    app._takes_deferred_fire = lambda sid, due: False
    app._clock_ok = lambda now=None: (True, "")
    traces = []
    app.trace = lambda ev, **kw: traces.append(ev)
    said = []
    real_say = app._say

    async def say(t, **kw):
        said.append(t)
        return await real_say(t, **kw)
    app._say = say

    built = {}
    real_delegate = app._delegate_fresh

    async def spy(title, brief, **kw):
        built["title"], built["brief"] = title, brief
        return await real_delegate(title, brief, **kw)
    app._delegate_fresh = spy

    sid = app.store.schedule_add(86400, time.time() - 5, text)

    async def go():
        delivery = asyncio.create_task(app._delivery_loop())
        loop = asyncio.create_task(app._schedule_loop())
        try:
            for _ in range(limit):
                await asyncio.sleep(0.05)
                rows = app.store.schedule_runs(sid, 5)
                if rows and rows[0]["status"] != "running":
                    break
            await asyncio.sleep(0.3)
        finally:
            for t in (loop, delivery):
                t.cancel()
                try:
                    await t
                except asyncio.CancelledError:
                    pass
            srv.stop()
    run(asyncio.wait_for(go(), timeout=90))
    # the facts, read here: a module-scoped app is closed when the first test
    # that used it ends, so the tests read this dict and never the store
    task = app.store.task_get(1)
    return {
        "brief": built.get("brief"),
        "runs": app.store.schedule_runs(sid, 5),
        "traces": traces,
        "said": said,
        "texts": [b for k, b in app.tg.sent if k == "text"],
        "delivered": (task["delivered"] if task is not None else None),
        "requests": len(srv.requests),
    }


@pytest.fixture(scope="module")
def a_fired_text_job(tmp_path_factory):
    """One fire of his "say good morning" job, read by the two tests below.

    They share it because the brief under test is the one the FIRE builds:
    a test that wrote that brief itself would stay green on the day the fire
    stopped marking our instruction as ours, which is half the fix.
    """
    return _fired(tmp_path_factory.mktemp("a_scheduled_text_job"), ASK,
                  [{"content": "Good morning.\nSTATUS: DONE"}])


# ---------- 1. the brief the fire builds ----------

def test_the_scheduled_instruction_is_not_the_ask(a_fired_text_job):
    """The brief the fire really builds names no document, and no reader may
    say it does. RED at 5a32f024: `_wants_pdf` and `_explicit_doc_ask` both
    return True there, because our own instruction carries the word."""
    brief = a_fired_text_job["brief"]
    assert _ask_only(brief) == ASK, brief
    assert _wants_pdf(TITLE, brief) is False
    assert _explicit_doc_ask(TITLE, brief) is False
    assert _wants_file(TITLE, brief) is False
    assert _wants_spreadsheet(TITLE, brief) is False
    ask = _doc_ask(_NoOrigin(), 1, TITLE, brief)
    assert "pdf" not in ask.lower(), ask
    assert "good morning" in ask, ask


def test_a_document_word_inside_our_scope_line_is_not_an_ask():
    """The reader itself, both ways round: a document word after the marker
    is ours and is not the ask; a document word before it is his and is."""
    assert _wants_pdf("", "say good morning\n\nScope: do not build a PDF") \
        is False
    assert _wants_file("", "say good morning\n\nScope: do not build a PDF") \
        is False
    assert _wants_pdf("", "make a pdf\n\nScope: answer in plain text") is True
    assert _ask_only("say good morning\n\nScope: anything at all") == \
        "say good morning"


# ---------- 2. the run, end to end through the fire loop ----------

def test_a_scheduled_text_job_ends_done_and_delivers(a_fired_text_job):
    """His job is "say good morning" and the worker answers in text. The run
    ends clean, he gets the line once, and no bounce happens.

    RED at 5a32f024: the run bounces once with a brief telling the worker to
    build a PDF, then ends failed with "no pdf was produced"."""
    fired = a_fired_text_job
    assert "Scope:" in fired["brief"], fired["brief"]
    rows, traces = fired["runs"], fired["traces"]
    # the run row's success word in this tree is the task's own ("done");
    # what the plan calls "ok" is this: the fire ended and nothing failed
    assert rows[0]["status"] == "done", rows[0]
    assert "worker_no_pdf_retry" not in traces, traces
    assert "worker_no_file_retry" not in traces, traces
    # one model call: no bounce, no second pass
    assert fired["requests"] == 1, fired["requests"]
    assert fired["texts"] == ["Good morning."], fired["texts"]
    assert fired["delivered"] == 1


def test_a_scheduled_job_that_asks_for_a_pdf_still_needs_one(tmp_path):
    """The control: a job whose own words ask for a PDF, answered in text
    with no file, still bounces and still ends failed. Green before and
    after - it is what proves nothing loosened."""
    fired = _fired(
        tmp_path, "make me a pdf brief of the monsoon",
        [{"content": "The monsoon arrives in June.\nSTATUS: DONE"},
         {"content": "The monsoon arrives in June.\nSTATUS: DONE"}])
    rows = fired["runs"]
    assert rows[0]["status"] == "failed", rows[0]
    assert "worker_no_pdf_retry" in fired["traces"], fired["traces"]
    assert "no pdf was produced" in (rows[0]["note"] or ""), rows[0]


# ---------- 3. the worker caveat on a job that did no work (#421) ----------
# The caveat is a fact about a run's work: the worker did not say whether it
# finished. A job that answered in one line and called no tool did no work, so
# there is nothing that could be part-finished - and the sentence, said on
# every scheduled delivery, is what stops the one true instance being read.

def test_a_job_that_did_no_work_is_not_told_a_worker_did_not_report(tmp_path):
    """#421: his "say good morning" job delivered "Good morning." plus
    "(The worker did not report whether it finished.)".

    The worker really ran - two model calls, the second the STATUS nudge - and
    really declared nothing, so the sentence was not a lie about the worker.
    It was a caveat about work that never existed: the run called no tool, so
    its answer is the whole of what it did."""
    fired = _fired(tmp_path, ASK, [{"content": "Good morning."},
                                   {"content": "Good morning."}])
    assert fired["texts"] == ["Good morning."], fired["texts"]
    assert fired["runs"][0]["status"] == "done", fired["runs"][0]
    assert "did not report" not in (fired["runs"][0]["note"] or ""), \
        fired["runs"][0]
    # the answer still reaches him, and the task closes as delivered
    assert fired["delivered"] == 1


def test_a_job_that_did_work_still_says_the_worker_did_not_report(tmp_path):
    """The control: a scheduled run that called a tool has work whose finish
    the worker never declared, and that is the delivery the sentence exists
    for. Nothing loosened."""
    # a tool the reduced set allows: shell is now handed to him as a card
    # (VISION rule 85), which is its own test, and this one is about the
    # delivery sentence of a run that did work
    fired = _fired(tmp_path, "look in the folder and say what is there", [
        {"tool_calls": [("list_files", {"path": "."})]},
        {"content": "The folder holds 3 files."},
        {"content": "The folder holds 3 files."}])
    note = fired["runs"][0]["note"] or ""
    assert "did not report whether it finished" in note, fired["runs"][0]
    assert fired["texts"] and "did not report" in fired["texts"][0], \
        fired["texts"]


def test_a_cut_answer_is_told_the_worker_did_not_report(tmp_path):
    """#423: a job that did no work is not the same as a job that finished.

    A scheduled answer cut by the token cap is undeclared, has no tool counts
    and no origin either, so the no-caveat branch took it and he read a line
    that stopped mid-thought with nothing saying so - the defect the sentence
    exists to prevent, through the door #421 opened. The answer has to end
    like a sentence before it can stand alone; this one does not."""
    cut = ("The morning looks clear across the city, with the sun breaking "
           "through by eight and staying until well past noon, when the "
           "clouds come back and the wind picks up from the south-west and")
    assert not cut.rstrip().endswith((".", "!", "?"))
    fired = _fired(tmp_path, ASK, [{"content": cut}, {"content": cut}])
    note = fired["runs"][0]["note"] or ""
    assert "did not report whether it finished" in note, fired["runs"][0]
    assert any("did not report" in t for t in fired["texts"]), fired["texts"]
