"""Dogfood T-cases verified against the memory rebuild head. Each test
reproduces one baseline scenario from docs/PROGRESS.md; the dogfood box
re-runs them live under keep-awake, these pin the code shapes."""
import json

import asyncio

from solus import dream as dr
from test_core import make_app, run
from test_dream import chatter
from solus.store import Store


def test_T1_supersede_job_current_answer_only(tmp_path):
    # Fleetline -> Crux: after the retire, only Crux answers
    st = Store(str(tmp_path))
    old = st.remember("fact", "works at Fleetline", status="confirmed",
                      source="chat", trust="owner")
    st.add_message("chat", "user", "I started at Crux this week")
    mid = st.db.execute("SELECT MAX(id) FROM messages").fetchone()[0]
    st.daily_note_add("job talk")
    chat, _ = chatter(json.dumps({"add": [], "drop": [], "retire": [
        {"id": old, "src": mid, "quote": "started at Crux"}]}))
    st.remember("fact", "works at Crux", status="confirmed",
                source="chat", trust="owner")
    r = run(dr.dream(st, chat, today="d1"))
    assert r["retired"] == 1
    hits = st.recall("where does he work")
    assert any("Crux" in h for h in hits)
    assert not any("Fleetline" in h for h in hits)


def test_T1b_supersede_city(tmp_path):
    # full front path: Goa stated, then "back in Pune"; the supersede
    # lane retires Goa, and no recall wording brings it back
    # KEYED (12-17): "noted" trips the claim-without-call retry, so each turn
    # makes two calls. One shared list let turn 1's retry eat the step written
    # for turn 2, and every step said "noted" so nothing noticed.
    script = {"front": {1: [{"content": "noted"}, {"content": "noted"}],
                        2: [{"content": "noted"}, {"content": "noted"}]},
              "memory": [
                  {"content": "fact: living in Goa right now"},
                  {"content": "fact: back in Pune now"}],
              "supersede": [{"content": "1"}]}
    app, srv = make_app(tmp_path, script)
    app.cfg.auto_memory = True

    async def go():
        await app.handle({"text": "living in Goa right now",
                          "message_id": 1})
        await asyncio.sleep(3.0)
        await app.handle({"text": "back in Pune now", "message_id": 2})
        await asyncio.sleep(3.0)
    run(asyncio.wait_for(go(), timeout=40))
    rows = app.store.db.execute(
        "SELECT text, superseded_by FROM memory ORDER BY id").fetchall()
    assert len(rows) == 2
    assert rows[0]["superseded_by"]     # Goa retired
    hits = app.store.recall("goa pune city living")
    assert any("Pune" in h for h in hits)
    assert not any("Goa" in h for h in hits)
    srv.stop()


def test_T3_preference_survives_restart(tmp_path):
    d = str(tmp_path)
    st = Store(d)
    st.remember("preference", "never schedule calls before 11am",
                source="chat", trust="owner")
    del st
    st2 = Store(d)          # reopen: rows, pages and the derived index
    hits = st2.recall("when can calls be scheduled")
    assert any("11am" in h for h in hits)
    assert st2.vault_fts_search("schedule calls")
    del st2


def test_T4a_tentative_stays_hedged(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "rahul said gst deadline might have moved",
                status="tentative", source="dream", trust="agent")
    hits = st.recall("gst deadline")
    assert hits and all("(tentative)" in h for h in hits)


def test_T4b_confirmed_has_no_stale_hedge(tmp_path):
    st = Store(str(tmp_path))
    mid = st.remember("fact", "gst deadline might be the 25th",
                      status="tentative", source="dream", trust="agent")
    st.memory_edit(mid, text="GST deadline confirmed as 25th",
                   status="confirmed")
    hits = st.recall("gst deadline")
    assert any("25th" in h for h in hits)
    assert not any("(tentative)" in h for h in hits)


def test_T6_forget_and_T6b_no_relearn(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "my bike reg is KA01AB1234", source="chat",
                trust="owner")
    r = st.forget_now("bike reg")
    assert r["ok"] and r["removed"]["memories"] == 1
    assert st.recall("bike reg") == []
    # T6b, under the ruling (main, 12-11 13:24): STORING and LIFTING are
    # different acts.  An owner's ADJACENT mention is new information and is
    # stored, but it does not lift the tombstone, so a derived mention of the
    # forgotten fact stays refused.
    adjacent = st.remember("fact", "saw the bike reg papers today",
                           source="chat", trust="owner")
    assert adjacent is not None                  # his words are kept
    assert st.remember("fact", "bike reg renewal is due in March",
                       source="dream", trust="agent") is None
    # a RESTATEMENT is his instruction and lifts the forget, after which a
    # derived mention is allowed again
    assert st.remember("fact", "my bike reg is KA01AB1234",
                       source="chat", trust="owner") is not None
    assert st.remember("fact", "bike reg renewal is due in March",
                       source="dream", trust="agent") is not None


def test_T7_owner_correction_supersedes(tmp_path):
    # the heuristic supersede misses "standup is at 6" -> "standup
    # moved to 7" (one shared word): the write-time supersede check's
    # light call is the path that retires it
    # KEYED (12-17): "noted" trips the claim-without-call retry, so each turn
    # makes two calls. One shared list let turn 1's retry eat the step written
    # for turn 2, and every step said "noted" so nothing noticed.
    script = {"front": {1: [{"content": "noted"}, {"content": "noted"}],
                        2: [{"content": "noted"}, {"content": "noted"}]},
              "memory": [
                  {"content": "fact: standup is at 6"},
                  {"content": "fact: standup moved to 7"}],
              "supersede": [{"content": "1"}]}
    app, srv = make_app(tmp_path, script)
    app.cfg.auto_memory = True

    async def go():
        await app.handle({"text": "standup is at 6", "message_id": 1})
        await asyncio.sleep(3.0)
        await app.handle({"text": "standup moved to 7", "message_id": 2})
        await asyncio.sleep(3.0)
    run(asyncio.wait_for(go(), timeout=40))
    rows = app.store.db.execute(
        "SELECT text, superseded_by FROM memory ORDER BY id").fetchall()
    assert len(rows) == 2
    assert rows[0]["superseded_by"]     # the 6pm row retired
    hits = app.store.recall("when is standup")
    assert any("7" in h for h in hits)
    assert not any("at 6" in h for h in hits)
    srv.stop()


def test_forget_keeps_storing_and_lifting_apart(tmp_path):
    """RULING (main, 12-11 13:24): the tombstone governs re-ingestion, not
    whether his own words are kept.  Three directions, pinned by name:
    a restatement lifts, an adjacent mention stores without lifting, and a
    derived mention stays refused after an adjacent mention."""
    st = Store(str(tmp_path))
    st.remember("fact", "my bike reg is KA01AB1234", source="chat",
                trust="owner")
    st.forget_now("bike reg")
    # 1. adjacent mention: stored, tombstone untouched
    assert st.remember("fact", "saw the bike reg papers today",
                       source="chat", trust="owner") is not None
    # 2. derived mention still refused
    assert st.remember("fact", "bike reg renewal is due in March",
                       source="dream", trust="agent") is None
    # 3. restatement lifts the forget, and a derived mention is allowed again
    assert st.remember("fact", "my bike reg is KA01AB1234",
                       source="chat", trust="owner") is not None
    assert st.remember("fact", "bike reg renewal is due in March",
                       source="dream", trust="agent") is not None
