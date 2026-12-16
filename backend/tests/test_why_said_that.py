"""Why it said that: the record behind one message (main 12-16).

He can reply to anything the app sent and ask why, and the answer comes from
what was written down when it happened - the turn his words opened, the events
the log recorded while that turn ran, and the delivery ledger row when the line
was a send on his behalf - instead of the model reading the transcript back and
producing a reason that sounds right.

The honesty is the feature. A message with no record says so; a window with no
events says it has none. What this replaces is the plausible explanation.
"""
import json
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from solus import why  # noqa: E402
from solus.store import Store  # noqa: E402
from test_core import make_app, run  # noqa: E402


def _log(data_dir, events):
    """Write log.jsonl the way the app writes it: one JSON line per event."""
    with open(os.path.join(data_dir, "log.jsonl"), "w", encoding="utf-8") as f:
        for ev, ts in events:
            f.write(json.dumps({"ts": ts, "event": ev}) + "\n")


# ---------- the question ----------

@pytest.mark.parametrize("text", [
    "why did you say that", "why?", "why", "How come you told me that",
    "why did you tell me that?", "what made you say that",
])
def test_a_why_question_is_recognised(text):
    assert why.looks_like_why(text)


@pytest.mark.parametrize("text", [
    "why is the sky blue",                 # about the world, not about a line
    "why did the build fail on tuesday",   # a question for the model
    "book me a table for two please",      # not a question at all
    "why " + "and " * 12,                  # not a short reply
])
def test_a_question_about_the_world_is_not_this(text):
    assert not why.looks_like_why(text)


# ---------- the record ----------

def test_a_said_row_is_found_by_the_id_a_reply_points_at():
    st = Store(tempfile.mkdtemp())
    st.said_add("41", 7, None, "the first line")
    st.said_add("42", 8, None, "the second line")
    assert st.said_by_mid("42")["text"] == "the second line"
    assert st.said_last()["text"] == "the second line"
    assert st.said_by_mid("99") is None


def test_no_record_says_so_instead_of_explaining():
    st = Store(tempfile.mkdtemp())
    line = why.explain(st, st.data_dir, mid="404")
    assert "no record" in line
    assert "guessed" in line


def test_the_answer_names_the_turn_the_events_and_nothing_it_cannot_know():
    st = Store(tempfile.mkdtemp())
    turn = st.turn_begin("chat", "what is the weather", msg_id=1)
    ts = 1_000.0
    # the turn opened before the answer, in the same clock as the log
    st.db.execute("UPDATE turns SET ts=? WHERE id=?", (ts - 4, turn))
    st.db.commit()
    _log(st.data_dir, [("inbound", ts - 3), ("tool_weather", ts - 2),
                       ("outgoing_guards", ts - 1), ("send_ok", ts)])
    st.said_add("51", None, turn, "it is 24 and clear", now=ts)
    line = why.explain(st, st.data_dir, mid="51")
    assert "it is 24 and clear" in line
    assert "what is the weather" in line
    assert "tool_weather" in line and "send_ok" in line
    # the asking is not the answer
    assert "inbound" not in line and "outgoing_guards" not in line


def test_a_window_with_no_events_says_it_has_none():
    st = Store(tempfile.mkdtemp())
    st.said_add("52", None, None, "something it said", now=5_000.0)
    line = why.explain(st, st.data_dir, mid="52")
    assert "no events" in line
    assert "guess" in line


def test_a_send_to_another_person_names_the_recipient_and_the_status():
    st = Store(tempfile.mkdtemp())
    pid = st.person_add("Mum", phones=["+919000000001"]) \
        if hasattr(st, "person_add") else None
    st.db.execute(
        "INSERT INTO outbound(person_id, name, channel, address, words,"
        " status, error, message_id, ts) VALUES (?,?,?,?,?,?,?,?,?)",
        (pid, "Mum", "telegram", "1", "on my way", "failed",
         "the chat is gone", "61", 9_000.0))
    st.db.commit()
    st.said_add("61", None, None, "sent to Mum", now=9_000.0)
    line = why.explain(st, st.data_dir, mid="61")
    assert "Mum" in line and "failed" in line and "the chat is gone" in line


def test_the_rotation_is_read_too():
    """A turn that crossed the 1 MB boundary is not lost."""
    st = Store(tempfile.mkdtemp())
    with open(os.path.join(st.data_dir, "log.jsonl.1"), "w") as f:
        f.write(json.dumps({"ts": 2_000.0, "event": "tool_gmail_search"}) + "\n")
    st.said_add("71", None, None, "found it", now=2_001.0)
    line = why.explain(st, st.data_dir, mid="71")
    assert "tool_gmail_search" in line


# ---------- through the chat path ----------

def _app(tmp_path):
    return make_app(tmp_path, {"front": [], "quick": []})


def _last(app):
    return [b for k, b in app.tg.sent if k == "text"][-1]


def test_a_reply_to_its_own_message_is_answered_from_the_record(tmp_path):
    app, srv = _app(tmp_path)
    try:
        run(app._say("the deploy is green", reply_to=1))
        mid = app.store.said_last()["mid"]
        assert mid, "the send left no said row to point at"
        run(app.handle({"text": "why did you say that", "message_id": 9,
                        "chat_id": 1, "from_id": 1,
                        "reply_to_mid": mid, "reply_to_from_bot": True}))
        said = _last(app)
        assert "the deploy is green" in said, said
        # no model turn ran: the scripts are empty and this answered anyway
        assert "The turn did:" in said or "no events" in said, said
    finally:
        srv.stop()


def test_a_reply_with_no_record_says_so_and_still_answers(tmp_path):
    app, srv = _app(tmp_path)
    try:
        run(app.handle({"text": "why?", "message_id": 9, "chat_id": 1,
                        "from_id": 1, "reply_to_mid": "12345",
                        "reply_to_from_bot": True}))
        said = _last(app)
        assert "no record" in said, said
    finally:
        srv.stop()


def test_why_about_a_message_that_is_not_ours_is_left_to_the_model(tmp_path):
    """A reply to someone else's line is not this: the record has nothing to
    say about it, and the turn belongs to the model."""
    app, srv = _app(tmp_path)
    try:
        run(app.handle({"text": "why did you say that", "message_id": 9,
                        "chat_id": 1, "from_id": 1, "reply_to_mid": "12345",
                        "reply_to_from_bot": False}))
        assert not any("no record" in b for k, b in app.tg.sent
                       if k == "text"), [b for k, b in app.tg.sent]
    finally:
        srv.stop()


def test_the_why_command_answers_for_the_newest_line(tmp_path):
    app, srv = _app(tmp_path)
    try:
        run(app._say("the build finished at four"))
        run(app._command("/why", {"message_id": 2}))
        assert "the build finished at four" in _last(app)
    finally:
        srv.stop()


def test_the_said_row_keeps_the_turn_it_answered(tmp_path):
    """The link from a line back to the turn is what makes the answer about
    that line and not about the last thing that happened."""
    st = Store(tempfile.mkdtemp())
    turn = st.turn_begin("chat", "how tall is the tower", msg_id=3)
    st.said_add("81", 1, turn, "330 metres", now=1_000.0)
    row = st.said_by_mid("81")
    assert st.turn_get(row["turn_id"])["text"] == "how tall is the tower"
