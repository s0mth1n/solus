"""A model that answers with nothing, or only {} / [] / null, never sends
that to the owner (bug: literal "{}" after a failed phone_ping)."""

import asyncio
import json

import pytest

from solus.llm import is_void_text
from test_core import make_app, run


@pytest.mark.parametrize("t", [
    "", "  ", "\n", "{}", " { } ", "[]", "null", "NULL", "undefined",
    "```json\n{}\n```", '"{}"', "{}.", None])
def test_void_texts(t):
    assert is_void_text(t)


@pytest.mark.parametrize("t", [
    "ok", "None of them worked.", '{"a": 1}', "[1]", "Done.", "no",
    "The result is {}", "null pointer fixed"])
def test_real_texts_are_not_void(t):
    assert not is_void_text(t)


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def test_front_bare_braces_never_reach_owner(tmp_path):
    # the model answers "{}" twice (retry also empty), then the guard speaks
    script = {"front": [{"content": "{}"}, {"content": "{}"},
                        {"content": "{}"}, {"content": "{}"}], "worker": []}
    app, srv = make_app(tmp_path, script)
    run(asyncio.wait_for(app.handle({"text": "ping my phone",
                                     "message_id": 1}), 30))
    srv.stop()
    texts = _texts(app)
    assert texts, "owner must get something"
    assert all(not is_void_text(t) for t in texts), texts
    assert not any(t.strip() in ("{}", "[]", "null") for t in texts)


def test_front_retries_once_then_answers(tmp_path):
    script = {"front": [{"content": "{}"}, {"content": "Phone is offline."}],
              "worker": []}
    app, srv = make_app(tmp_path, script)
    run(asyncio.wait_for(app.handle({"text": "is my phone on?",
                                     "message_id": 1}), 30))
    srv.stop()
    assert "Phone is offline." in _texts(app)
    assert not any(is_void_text(t) for t in _texts(app))


def test_front_whitespace_reply_is_not_sent(tmp_path):
    script = {"front": [{"content": "   "}] * 4, "worker": []}
    app, srv = make_app(tmp_path, script)
    run(asyncio.wait_for(app.handle({"text": "hello there",
                                     "message_id": 1}), 30))
    srv.stop()
    assert all(not is_void_text(t) for t in _texts(app))
    assert _texts(app)


def test_worker_bare_braces_final_is_not_delivered(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("Ping phone", "ping the phone")
    app.store.task_finish(tid, "done", "{}", [])
    sent = []

    async def send(t, reply_to=None, buttons=None):
        sent.append(t)
        return 1
    app.tg.send = send
    run(app._deliver({"task_id": tid, "ok": True, "text": "{}", "files": []}))
    srv.stop()
    assert not any(is_void_text(t) for t in sent), sent
    assert app.store.kv_get(f"empty_bounce:{tid}") == "1"   # re-run once


def test_worker_bare_braces_twice_says_couldnt_finish(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("Ping phone", "ping the phone")
    app.store.task_finish(tid, "done", "[]", [])
    app.store.kv_set(f"empty_bounce:{tid}", "1")
    sent = []

    async def send(t, reply_to=None, buttons=None):
        sent.append(t)
        return 1
    app.tg.send = send
    run(app._deliver({"task_id": tid, "ok": True, "text": "[]", "files": []}))
    srv.stop()
    assert sent and "Couldn't finish" in sent[0]
    assert not any(is_void_text(t) for t in sent)


def test_empty_marker_text_is_void():
    for t in ("(empty)", " (Empty). ", "(no reply)", "{}", ""):
        assert is_void_text(t), t
    assert not is_void_text("Empty the dishwasher at 6")


def test_empty_completion_mid_turn_retries_before_fallback(tmp_path):
    """Provider weather between tool calls returns empty completions: the
    turn retries them instead of ending on the 'Couldn't start that'
    fallback that contradicts work already done (dogfood: fallback fired
    mid-turn, then the schedules it denied were already live)."""
    app, srv = make_app(tmp_path, {"front": [
        {"tool_calls": [("schedule_task", {"when": "friday 8am",
                                           "text": "check the challan"})]},
        {"content": ""},                  # weather: empty completion
        {"content": "set for friday 8am"}],
        "worker": [{"content": "done"}]})

    def cards():
        return [b for k, b in app.tg.sent if k == "text"
                and "Okay to run this" in b]

    async def go():
        asyncio.ensure_future(app.handle(
            {"text": "remind me friday 8am to check the challan",
             "message_id": 1}))
        await asyncio.sleep(4)
    run(asyncio.wait_for(go(), timeout=30))
    texts = [b for k, b in app.tg.sent if k == "text"
             and "Okay to run" not in b]
    # ONE BOOKING, ONE SENTENCE (12-17). This used to look for the model's
    # own paraphrase, "set for friday 8am", which the product no longer sends:
    # the ack is composed from the row it wrote, so it names the resolved day
    # and clock. Asserted as equality, not a fragment - a second sentence
    # appended to the ack would be the same defect one level down, and a
    # substring would never see it. The day and clock come from the row so the
    # test does not pin the calendar; what is pinned is that the ack is the
    # whole message.
    import datetime as _dt
    _due = app.store.db.execute(
        "SELECT next_due FROM schedules").fetchone()["next_due"]
    _when = _dt.datetime.fromtimestamp(
        _due, _dt.timezone(_dt.timedelta(hours=5, minutes=30)))
    _want = (f"Reminder set for {_when.strftime('%a %d %b')}, "
             f"{_when.strftime('%-I:%M %p')}: check the challan")
    assert texts == [_want], texts
    assert not any("Couldn't start that" in t for t in texts), texts
    srv.stop()


def test_persistent_empty_completions_still_fall_back(tmp_path):
    """The retry is bounded: a chain of empty completions still ends on
    the fallback, never on read."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    calls = []

    async def empty_chat(*a, **k):
        calls.append(1)
        return {"content": "", "tool_calls": [], "truncated": False}
    app._chat = empty_chat

    async def go():
        await app.handle({"text": "ping", "message_id": 2})
    run(asyncio.wait_for(go(), timeout=30))
    texts = [b for k, b in app.tg.sent if k == "text"]
    # the sentence changed when an empty completion started running the
    # ask instead of asking him to repeat it (e84697e); what this test
    # protects is unchanged: he is told, in words, that nothing ran
    assert texts, "an empty completion must never end on read"
    assert any("came back empty" in t and "nothing ran" in t
               for t in texts), texts
    assert not any(is_void_text(t) for t in texts), texts
    assert len(calls) == 3          # initial + two bounded retries
    srv.stop()
