"""What reaches him is written for a person, not for a log.

Two lines on the deployed box tonight (main 12-16):

  "AllProvidersDown: all providers unavailable, retry in 5s (every key is rate
   limited right now ...)" - everything after the colon was written for a
  person, and the first word was written for a log, so a man reads a crash.

  "No document came out of that run; what it found is above." - appended to a
  failure that never produced a run: a sentence about findings that did not
  exist, which is the same defect as a false claim, quieter.

The rule these pin: the type name stays in the trace, the sentence after it is
what he gets, and a sentence about a report is only said beside a report.
"""

import asyncio

import pytest

from test_core import make_app, run
from solus import agent as agent_mod
from solus.llm import AllProvidersDown


def _said(app):
    said = []

    async def _capture(line):
        said.append(line)

    app._poll_say = _capture
    return said


def test_the_class_name_stays_in_the_log_and_the_sentence_reaches_him():
    exc = AllProvidersDown(5, provider="groq-main", model="m1",
                           reason="every key is rate limited right now")
    words = agent_mod._cause_words(exc)
    assert "AllProvidersDown" not in words, words
    assert "all providers unavailable" in words, words


def test_a_type_with_nothing_behind_it_says_so_instead_of_naming_itself():
    class OddFailure(Exception):
        pass

    words = agent_mod._cause_words(OddFailure())
    assert "OddFailure" not in words, words
    assert words == "it did not say why", words


def test_a_loop_death_line_never_carries_the_exception_class_name(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    said = _said(app)

    async def dies():
        app._stopping = True        # one pass is enough: the line is the test
        raise AllProvidersDown(5, provider="groq-main",
                               reason="every key is rate limited right now")

    try:
        run(asyncio.wait_for(app._loop_supervisor("poll", dies), timeout=20))
    finally:
        srv.stop()
    assert said, "the loop death said nothing at all"
    line = " ".join(said)
    assert "AllProvidersDown" not in line, line
    assert "all providers unavailable" in line, line


def test_a_failed_run_is_not_told_a_document_did_not_come_out(tmp_path):
    """The note belongs beside a report that ran. A failure that produced no
    findings must not be told what it found is above."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    sent = []

    async def _capture(text, **kw):
        sent.append(str(text))
        return True

    app._say = _capture
    try:
        tid = app.store.task_create("goa trip", "plan the goa trip",
                                    origin_msg=1)
        res = {"task_id": tid, "ok": False,
               "text": "all providers unavailable, retry in 5s"}
        run(asyncio.wait_for(app._deliver_inner(res), timeout=20))
    finally:
        srv.stop()
    body = " ".join(sent)
    assert body, "nothing was said for a failed run"
    assert "No document came out of that run" not in body, body
