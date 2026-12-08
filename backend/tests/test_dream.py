import asyncio
import json
import time

from solus import dream as dr
from solus.store import Store


def run(c):
    return asyncio.run(c)


def chatter(reply):
    calls = []

    async def chat(msgs):
        calls.append(msgs)
        if isinstance(reply, Exception):
            raise reply
        return reply
    return chat, calls


def test_parse_proposal_tolerant():
    ok = '```json\n{"add":[{"kind":"preference","text":"likes tea in the morning"}],"drop":[3,"4",true]}\n```'
    p = dr.parse_proposal(ok)
    assert p["add"] == [{"kind": "preference",
                         "text": "likes tea in the morning"}]
    assert p["drop"] == [3, 4]
    for bad in ("", None, "no json", "{oops", "[1,2]", '{"add":5}'):
        assert dr.parse_proposal(bad) == {"add": [], "drop": [],
                                          "people": []}


def test_parse_caps_and_cleans():
    adds = [{"kind": "weird", "text": f"fact number {i} is long enough"}
            for i in range(9)] + [{"kind": "fact", "text": "x"}, "str"]
    p = dr.parse_proposal(json.dumps({"add": adds, "drop": list(range(9))}))
    assert len(p["add"]) == dr.MAX_ADD and p["add"][0]["kind"] == "fact"
    assert len(p["drop"]) == dr.MAX_DROP
    long = dr.parse_proposal(json.dumps(
        {"add": [{"kind": "fact", "text": "y" * 1000}]}))
    assert len(long["add"][0]["text"]) == dr.MAX_FACT


def test_dream_adds_tentative_and_drops_only_tentative(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "confirmed thing stays", status="confirmed")
    st.remember("fact", "stale guess", status="tentative")
    st.daily_note_add("talked about the trip")
    ids = {r["text"]: r["id"] for r in
           st.db.execute("SELECT id, text FROM memory")}
    reply = json.dumps({"add": [{"kind": "project",
                                 "text": "planning a trip in March"}],
                        "drop": [ids["confirmed thing stays"],
                                 ids["stale guess"], 999]})
    chat, calls = chatter(reply)
    r = run(dr.dream(st, chat, today="2026-12-06"))
    assert r == {"ran": True, "added": 1, "dropped": 1, "people": 0}
    rows = {x["text"]: x["status"] for x in
            st.db.execute("SELECT text, status FROM memory")}
    assert rows["confirmed thing stays"] == "confirmed"
    assert rows["stale guess"] == "tentative"          # kept, not deleted
    assert st.db.execute("SELECT superseded_by FROM memory WHERE text="
                         "'stale guess'").fetchone()[0] == 0
    assert not st.recall("stale guess")
    t = st.db.execute("SELECT trust, source FROM memory WHERE text LIKE "
                      "'planning a trip%'").fetchone()
    assert (t[0], t[1]) == ("agent", "dream")
    assert rows["planning a trip in March"] == "tentative"
    assert "talked about the trip" in calls[0][1]["content"]


def test_dream_once_per_day(tmp_path):
    st = Store(str(tmp_path))
    st.daily_note_add("something")
    chat, calls = chatter('{"add":[],"drop":[]}')
    assert run(dr.dream(st, chat, today="d1"))["ran"]
    assert run(dr.dream(st, chat, today="d1")) == {
        "ran": False, "why": "already_ran"}
    st.daily_note_add("something new")
    assert run(dr.dream(st, chat, today="d2"))["ran"]
    assert len(calls) == 2


def test_dream_nothing_to_review_no_model_call(tmp_path):
    st = Store(str(tmp_path))
    chat, calls = chatter("x")
    assert run(dr.dream(st, chat, today="d1"))["why"] == "nothing_to_review"
    assert calls == []


def test_dream_error_retries_later(tmp_path):
    st = Store(str(tmp_path))
    st.daily_note_add("something")
    chat, _ = chatter(RuntimeError("429"))
    assert run(dr.dream(st, chat, today="d1")) == {"ran": False, "why": "error"}
    chat2, _ = chatter('{"add":[],"drop":[]}')
    assert run(dr.dream(st, chat2, today="d1"))["ran"]


def test_garbage_reply_changes_nothing(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "keep me", status="tentative")
    st.daily_note_add("a note")
    chat, _ = chatter("I could not decide.")
    r = run(dr.dream(st, chat, today="d1"))
    assert r == {"ran": True, "added": 0, "dropped": 0, "people": 0}
    assert st.db.execute("SELECT COUNT(*) FROM memory").fetchone()[0] == 1


def _conv(n):
    msgs = [{"role": "system", "content": "s"},
            {"role": "user", "content": "go"}]
    for i in range(n):
        msgs.append({"role": "assistant", "content": None, "tool_calls": [
            {"id": f"c{i}", "type": "function",
             "function": {"name": "t", "arguments": "{}"}}]})
        msgs.append({"role": "tool", "tool_call_id": f"c{i}",
                     "content": "R" * 1000})
    return msgs


def test_fold_keeps_structure_and_recent():
    m = _conv(10)
    f = dr.fold_steps(m, keep_recent=3)
    assert len(f) == len(m)
    assert [x["role"] for x in f] == [x["role"] for x in m]
    tools = [x for x in f if x["role"] == "tool"]
    assert all(t["content"].startswith("[folded]") for t in tools[:7])
    assert all(t["content"] == "R" * 1000 for t in tools[7:])
    assert [t["tool_call_id"] for t in tools] == [f"c{i}" for i in range(10)]
    assert m[3]["content"] == "R" * 1000          # input not mutated


def test_fold_idempotent_and_short_untouched():
    m = _conv(5)
    once = dr.fold_steps(m, keep_recent=1)
    assert dr.fold_steps(once, keep_recent=1) == once
    short = [{"role": "tool", "tool_call_id": "a", "content": "ok"}] * 3
    assert dr.fold_steps(short, keep_recent=1) == short
    assert dr.fold_steps([], 3) == []
    assert len(dr.fold_steps(_conv(2), keep_recent=0)[3]["content"]) < 300


def test_fold_non_string_content():
    m = [{"role": "tool", "tool_call_id": "a", "content": {"k": "v" * 500}},
         {"role": "tool", "tool_call_id": "b", "content": "x"}]
    f = dr.fold_steps(m, keep_recent=1)
    assert f[0]["content"].startswith("[folded]")


def test_recovery_note(tmp_path):
    st = Store(str(tmp_path))
    assert dr.recovery_note(st) == ""
    st.task_create("Write the report", "b")
    st.reminder_add(time.time() + 300, "stand up")
    st.daily_note_add("owner prefers short replies")
    n = dr.recovery_note(st)
    assert "Write the report" in n and "stand up" in n
    assert "short replies" in n and "just compacted" in n


def test_register_hook(tmp_path):
    class A:
        store = Store(str(tmp_path))
    a = A()
    dr.register(a)
    assert callable(a.dream_pass) and a.fold_steps is dr.fold_steps
    assert a.recovery_note() == ""


def test_quiet_night_costs_no_call_and_cursor_makes_it_idempotent(tmp_path):
    st = Store(str(tmp_path))
    st.daily_note_add("bought a kettle")
    chat, calls = chatter(json.dumps({"add": [
        {"kind": "fact", "text": "owner bought a kettle"}], "drop": []}))
    assert run(dr.dream(st, chat, today="d1"))["added"] == 1
    # next day, no new notes: skipped, no model call, nothing re-added
    assert run(dr.dream(st, chat, today="d2"))["why"] == "nothing_to_review"
    assert len(calls) == 1
    st.daily_note_add("another")
    assert run(dr.dream(st, chat, today="d3"))["ran"]
    # the same fact proposed twice is one row
    n = st.db.execute("SELECT COUNT(*) FROM memory WHERE text LIKE "
                      "'owner bought%'").fetchone()[0]
    assert n == 1


def test_failed_call_does_not_move_the_cursor(tmp_path):
    st = Store(str(tmp_path))
    st.daily_note_add("n1")
    bad, _ = chatter(RuntimeError("402"))
    assert run(dr.dream(st, bad, today="d1"))["why"] == "error"
    assert st.kv_get(dr.KV_CURSOR, "0") == "0"
    ok, _ = chatter('{"add":[],"drop":[]}')
    assert run(dr.dream(st, ok, today="d1"))["ran"]
    assert st.kv_get(dr.KV_CURSOR) != "0"


def test_quiet_check_does_not_use_up_the_day(tmp_path):
    st = Store(str(tmp_path))
    chat, calls = chatter('{"add":[],"drop":[]}')
    assert run(dr.dream(st, chat, today="d1"))["why"] == "nothing_to_review"
    st.daily_note_add("late note")                  # arrives the same day
    assert run(dr.dream(st, chat, today="d1"))["ran"] and len(calls) == 1


def test_negative_and_zero_drop_ids_rejected_and_caps_hold_unparsed(tmp_path):
    p = dr.parse_proposal(json.dumps({"add": [], "drop": [-3, 0, "0", "-1", 5]}))
    assert p["drop"] == [5]
    st = Store(str(tmp_path))
    big = {"add": [{"kind": "fact", "text": f"fact number {i} here"}
                   for i in range(50)], "drop": list(range(1, 50))}
    r = dr.apply_proposal(st, big)                  # bypassing parse_proposal
    assert r["added"] == dr.MAX_ADD


def test_dream_facts_never_carry_a_guessed_source_message(tmp_path):
    st = Store(str(tmp_path))
    st.add_message("chat", "user", "hello there")
    st.daily_note_add("bought a kettle")
    chat, _ = chatter(json.dumps({"add": [
        {"kind": "fact", "text": "owner bought a kettle"}], "drop": []}))
    run(dr.dream(st, chat, today="d1"))
    assert st.db.execute("SELECT source_message_id FROM memory WHERE text "
                         "LIKE 'owner bought%'").fetchone()[0] is None
