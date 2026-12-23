import asyncio
import json
import time

from stick import dream as dr
from stick.store import Store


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
    ok = ('```json\n{"add":[{"kind":"preference","text":"likes tea in the '
          'morning","src":3,"quote":"i like tea in the morning"}],'
          '"drop":[{"id":3,"src":9,"quote":"stale"},'
          '{"id":"4","src":9,"quote":"stale"},true]}\n```')
    p = dr.parse_proposal(ok)
    assert p["add"] == [{"kind": "preference",
                         "text": "likes tea in the morning",
                         "src": 3, "quote": "i like tea in the morning"}]
    assert [d["id"] for d in p["drop"]] == [3, 4]
    for bad in ("", None, "no json", "{oops", "[1,2]", '{"add":5}'):
        assert dr.parse_proposal(bad) == {"add": [], "drop": [],
                                          "retire": [], "people": []}
    # no evidence, no op: the model cannot act on uncited memory
    assert dr.parse_proposal(
        '{"add":[{"kind":"fact","text":"a long enough text here"}]}'
    )["add"] == []
    assert dr.parse_proposal('{"drop":[3,4]}')["drop"] == []
    assert dr.parse_proposal(
        '{"retire":[{"id":2,"src":0,"quote":""}]}')["retire"] == []


def test_parse_caps_and_cleans():
    ev = {"src": 1, "quote": "q1234"}
    adds = [{"kind": "weird", "text": f"fact number {i} is long enough",
             **ev} for i in range(9)] + [
        {"kind": "fact", "text": "x", **ev}, "str"]
    drops = [{"id": i, **ev} for i in range(9)]
    p = dr.parse_proposal(json.dumps({"add": adds, "drop": drops}))
    assert len(p["add"]) == dr.MAX_ADD and p["add"][0]["kind"] == "fact"
    assert len(p["drop"]) == dr.MAX_DROP
    long = dr.parse_proposal(json.dumps(
        {"add": [{"kind": "fact", "text": "y" * 1000, **ev}]}))
    assert len(long["add"][0]["text"]) == dr.MAX_FACT


def test_dream_adds_tentative_and_drops_only_tentative(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "confirmed thing stays", status="confirmed")
    st.remember("fact", "stale guess", status="tentative")
    st.daily_note_add("talked about the trip")
    ids = {r["text"]: r["id"] for r in
           st.db.execute("SELECT id, text FROM memory")}
    st.add_message("chat", "user", "I am planning a trip in March")
    mid = st.db.execute("SELECT MAX(id) FROM messages").fetchone()[0]
    ev = {"src": mid, "quote": "planning a trip in March"}
    reply = json.dumps({"add": [{"kind": "project",
                                 "text": "planning a trip in March", **ev}],
                        "drop": [{"id": ids["confirmed thing stays"], **ev},
                                 {"id": ids["stale guess"], **ev},
                                 {"id": 999, **ev}]})
    chat, calls = chatter(reply)
    r = run(dr.dream(st, chat, today="2026-12-06"))
    # A DROP THE PASS COULD NOT MAKE IS NAMED (#45, 12-19). The proposal asked
    # for two drops it was not allowed to make - a confirmed row and an id
    # that does not exist - and the answer says so instead of reporting a
    # clean pass. `dropped` still counts only the rows that were retired.
    assert r == {"ran": True, "added": 1, "dropped": 1, "retired": 0,
                 "people": 0, "lost": 2, "lost_ops": [
                     {"op": "drop", "id": ids["confirmed thing stays"],
                      "why": f"row {ids['confirmed thing stays']} is not a "
                             "tentative row this pass can drop"},
                     {"op": "drop", "id": 999,
                      "why": "row 999 is not a tentative row this pass can "
                             "drop"}]}
    rows = {x["text"]: x["status"] for x in
            st.db.execute("SELECT text, status FROM memory")}
    assert rows["confirmed thing stays"] == "confirmed"
    assert rows["stale guess"] == "tentative"          # kept, not deleted
    assert st.db.execute("SELECT superseded_by FROM memory WHERE text="
                         "'stale guess'").fetchone()[0] == 0
    assert not st.recall("stale guess")
    t = st.db.execute("SELECT trust, source, source_message_id FROM memory"
                      " WHERE text LIKE 'planning a trip%'").fetchone()
    assert (t[0], t[1]) == ("agent", "dream")
    assert t[2] == mid                       # the verified source message
    # THE STORED TEXT CARRIES THE DATE IT WAS RESOLVED ON (12-19). A fact
    # keeps the relative phrase as he said it plus the absolute date worked
    # out when he said it (dates.annotate, dogfood C9), so this row reads
    # "planning a trip in March (resolved: in march = Monday 2027-03-01)".
    # Pinning the bare sentence reds the moment the annotation changes - and
    # did: this assertion raised KeyError at 973f876a and afbdc503 with the
    # row present, tentative, and tied to its message. What this test is for
    # is that the entry lands at all, lands tentative, and is the one the
    # model proposed, so that is what it asks.
    added = [x for x in st.db.execute("SELECT text, status FROM memory")
             if x["text"].startswith("planning a trip in March")]
    assert len(added) == 1, [x["text"] for x in
                             st.db.execute("SELECT text FROM memory")]
    assert added[0]["status"] == "tentative"
    assert "talked about the trip" in calls[0][1]["content"]
    assert f"[{mid}]" in calls[0][1]["content"]   # messages reach the model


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
    assert r == {"ran": True, "added": 0, "dropped": 0, "retired": 0,
                 "people": 0, "lost": 0, "lost_ops": []}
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
    st.add_message("chat", "user", "I bought a kettle this morning")
    mid = st.db.execute("SELECT MAX(id) FROM messages").fetchone()[0]
    st.daily_note_add("bought a kettle")
    chat, calls = chatter(json.dumps({"add": [
        {"kind": "fact", "text": "owner bought a kettle",
         "src": mid, "quote": "bought a kettle"}], "drop": []}))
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
    ev = {"src": 1, "quote": "q1234"}
    p = dr.parse_proposal(json.dumps({"add": [], "drop": [
        {"id": -3, **ev}, {"id": 0, **ev}, {"id": "0", **ev},
        {"id": "-1", **ev}, {"id": 5, **ev}]}))
    assert [d["id"] for d in p["drop"]] == [5]
    st = Store(str(tmp_path))
    st.add_message("chat", "user", "the quick brown fox")
    mid = st.db.execute("SELECT MAX(id) FROM messages").fetchone()[0]
    big = {"add": [{"kind": "fact", "text": f"fact number {i} here",
                    "src": mid, "quote": "quick brown"}
                   for i in range(50)],
           "drop": [{"id": i, "src": mid, "quote": "quick brown"}
                    for i in range(1, 50)]}
    r = dr.apply_proposal(st, big)                  # bypassing parse_proposal
    assert r["added"] == dr.MAX_ADD


def test_dream_adds_without_evidence_are_dropped(tmp_path):
    # the old honesty rule (no guessed source id) is now stronger: no
    # verifiable source message + quote, no add at all
    st = Store(str(tmp_path))
    st.add_message("chat", "user", "hello there")
    st.daily_note_add("bought a kettle")
    chat, _ = chatter(json.dumps({"add": [
        {"kind": "fact", "text": "owner bought a kettle"}], "drop": []}))
    run(dr.dream(st, chat, today="d1"))
    assert st.db.execute("SELECT COUNT(*) FROM memory").fetchone()[0] == 0


def test_dream_adds_carry_their_verified_source_message(tmp_path):
    st = Store(str(tmp_path))
    st.add_message("chat", "user", "I bought a kettle today")
    mid = st.db.execute("SELECT MAX(id) FROM messages").fetchone()[0]
    st.daily_note_add("bought a kettle")
    chat, _ = chatter(json.dumps({"add": [
        {"kind": "fact", "text": "owner bought a kettle",
         "src": mid, "quote": "bought a kettle"}], "drop": []}))
    run(dr.dream(st, chat, today="d1"))
    assert st.db.execute("SELECT source_message_id FROM memory WHERE text "
                         "LIKE 'owner bought%'").fetchone()[0] == mid
    # a quote that is not in the cited message kills the op
    chat2, _ = chatter(json.dumps({"add": [
        {"kind": "fact", "text": "owner bought a toaster oven",
         "src": mid, "quote": "toaster oven"}], "drop": []}))
    run(dr.dream(st, chat2, today="d2"))
    assert st.db.execute("SELECT COUNT(*) FROM memory WHERE text LIKE "
                         "'%toaster%'").fetchone()[0] == 0


def test_dream_retire_confirmed_only_with_verified_quote(tmp_path):
    # a newer message contradicts a confirmed memory: the dream pass
    # archives it (superseded, valid_to set), never deletes
    st = Store(str(tmp_path))
    old = st.remember("fact", "works at Fleetline", status="confirmed",
                      source="chat", trust="owner")
    st.add_message("chat", "user", "I started at Crux this week")
    mid = st.db.execute("SELECT MAX(id) FROM messages").fetchone()[0]
    st.daily_note_add("new job talk")
    chat, _ = chatter(json.dumps({"add": [], "drop": [], "retire": [
        {"id": old, "src": mid, "quote": "started at Crux"}]}))
    r = run(dr.dream(st, chat, today="d1"))
    assert r["retired"] == 1
    row = st.db.execute("SELECT superseded_by, valid_to FROM memory "
                        "WHERE id=?", (old,)).fetchone()
    assert row["superseded_by"] == 0 and row["valid_to"] is not None
    assert st.db.execute("SELECT COUNT(*) FROM memory WHERE id=?",
                         (old,)).fetchone()[0] == 1      # archived, kept
    # same op shape with an invented quote changes nothing
    old2 = st.remember("fact", "lives in Goa", status="confirmed",
                       source="chat", trust="owner")
    st.daily_note_add("more job talk")
    chat2, _ = chatter(json.dumps({"add": [], "drop": [], "retire": [
        {"id": old2, "src": mid, "quote": "Fleetline fired him"}]}))
    r2 = run(dr.dream(st, chat2, today="d2"))
    assert r2["retired"] == 0
    assert st.db.execute("SELECT superseded_by FROM memory WHERE id=?",
                         (old2,)).fetchone()[0] is None


def test_dream_caps_hold_past_five_ops(tmp_path):
    # regression: more ops than MAX_RETIRE/MAX_DROP arrive, the caps
    # still hold (research loop 12-08)
    st = Store(str(tmp_path))
    subjects = ["alpha", "bravo", "charlie", "delta", "echo",
                "foxtrot", "golf"]
    for i, sub in enumerate(subjects):
        # distinct subjects: an id-numbered series must not collapse
        # into one supersede chain (research loop 12-08)
        st.remember("fact", f"confirmed {sub} fact number {i}",
                    status="confirmed", source="chat", trust="owner")
        st.remember("fact", f"tentative {sub} guess number {i}",
                    status="tentative", source="dream", trust="agent")
    st.add_message("chat", "user",
                   "everything about those facts was wrong")
    mid = st.db.execute("SELECT MAX(id) FROM messages").fetchone()[0]
    st.daily_note_add("fact talk")
    conf = [r["id"] for r in st.db.execute(
        "SELECT id FROM memory WHERE status='confirmed'")]
    tent = [r["id"] for r in st.db.execute(
        "SELECT id FROM memory WHERE status='tentative'")]
    reply = json.dumps({
        "add": [],
        "drop": [{"id": i, "src": mid, "quote": "was wrong"}
                 for i in tent],
        "retire": [{"id": i, "src": mid, "quote": "was wrong"}
                   for i in conf]})
    chat, _ = chatter(reply)
    r = run(dr.dream(st, chat, today="d1"))
    assert r["retired"] == dr.MAX_RETIRE == 5
    assert r["dropped"] == dr.MAX_DROP == 5
    p = dr.parse_proposal(reply)
    assert len(p["retire"]) == 5 and len(p["drop"]) == 5


# ---- memory rebuild step 7: cursor-based consolidator ----

def test_consolidate_extracts_and_moves_cursor(tmp_path):
    st = Store(str(tmp_path))
    st.add_message("chat", "user", "my gst filing deadline is the 25th")
    mid = st.db.execute("SELECT MAX(id) FROM messages").fetchone()[0]
    st.add_message("chat", "user", "lol nice")
    reply = json.dumps({"add": [{
        "kind": "fact", "text": "GST filing deadline is the 25th",
        "src": mid, "quote": "gst filing deadline is the 25th"}]})
    chat, _ = chatter(reply)
    r = run(dr.consolidate(st, chat))
    assert r["ran"] and r["added"] == 1 and r["seen"] == 2
    row = st.db.execute(
        "SELECT status, trust, source, source_message_id FROM memory"
        ).fetchone()
    assert row["status"] == "tentative" and row["trust"] == "agent"
    assert row["source"] == "consolidate"
    assert row["source_message_id"] == mid
    # the cursor moved past both messages: a second pass is a no-op,
    # so nothing is consolidated twice
    r2 = run(dr.consolidate(st, chatter(reply)[0]))
    assert r2 == {"ran": False, "why": "nothing_to_consolidate"}
    assert st.db.execute("SELECT COUNT(*) FROM memory").fetchone()[0] == 1


def test_consolidate_failed_call_keeps_cursor(tmp_path):
    st = Store(str(tmp_path))
    st.add_message("chat", "user", "mom's flight lands at 6pm friday")
    r = run(dr.consolidate(st, chatter(RuntimeError("down"))[0]))
    assert r == {"ran": False, "why": "error"}
    assert st.kv_get(dr.CON_CURSOR, "0") == "0"     # retried next tick


def test_consolidate_never_ingests_own_output(tmp_path):
    st = Store(str(tmp_path))
    # the agent's own restatement sits in history as an assistant row
    st.add_message("chat", "assistant",
                   "Noted: the gate code is 4417, got it.")
    aid = st.db.execute("SELECT MAX(id) FROM messages").fetchone()[0]
    st.add_message("chat", "user", "thanks!")
    # the input window is owner rows only
    rows = dr._new_owner_messages(st, 0)
    assert [r["id"] for r in rows] == [aid + 1]
    # and even a model that cites the assistant row is refused by the
    # evidence gate (it verifies against role='user' rows only)
    reply = json.dumps({"add": [{
        "kind": "fact", "text": "the gate code is 4417",
        "src": aid, "quote": "the gate code is 4417"}]})
    r = run(dr.consolidate(st, chatter(reply)[0]))
    assert r["ran"] and r["added"] == 0
    assert st.db.execute("SELECT COUNT(*) FROM memory").fetchone()[0] == 0


def test_consolidate_drops_unverifiable_ops(tmp_path):
    st = Store(str(tmp_path))
    st.add_message("chat", "user", "see you at dinner")
    mid = st.db.execute("SELECT MAX(id) FROM messages").fetchone()[0]
    reply = json.dumps({"add": [
        {"kind": "fact", "text": "dinner is at 8", "src": mid,
         "quote": "dinner is at 8 o clock"},     # invented quote
        {"kind": "fact", "text": "ghost", "src": 99999,
         "quote": "ghost message"}]})             # invented message
    r = run(dr.consolidate(st, chatter(reply)[0]))
    assert r["ran"] and r["added"] == 0
    assert st.db.execute("SELECT COUNT(*) FROM memory").fetchone()[0] == 0
