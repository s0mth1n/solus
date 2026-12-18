"""Follow-up dates on a person: a thing to come back to them about has a day
on it, the day is his and resolved in code, the answer carries how long since
he last spoke to them, and a closed one stops being due.

The gap this closes: the people record knew who someone is and what was said,
but nothing with a date on it, so "ask Suresh about the deposit on Friday" had
nowhere to live and nothing ever came back.
"""
import asyncio
import datetime
import time

from solus import agent as ag
from solus import brief, dates, people, tools
from test_core import make_app

DAY = 86400.0


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok."}]})
    app.tg.owner_id = 42
    return app, srv


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=60))


def _tool(app, _said="", **args):
    ctx = tools.ToolContext(app.cfg, app.store)
    ctx.is_worker = False

    async def go():
        tok = ag._TURN_TEXT.set(_said)
        try:
            return await tools.run_tool("person", args, ctx, app)
        finally:
            ag._TURN_TEXT.reset(tok)
    return _run(go())


def test_last_contact_is_the_newest_clock_and_follows_a_merge(tmp_path):
    app, srv = _app(tmp_path)
    store = app.store
    old = time.time() - 30 * DAY
    newer = time.time() - 2 * DAY
    people.ensure(store, "Suresh")
    people.touch(store, people.ensure(store, "Suresh"), old)
    people.ensure(store, "Suresh Kumar")
    people.touch(store, people.ensure(store, "Suresh Kumar"), old + DAY)
    keep, _ = people.find(store, "Suresh")
    other, _ = people.find(store, "Suresh Kumar")
    keep_id, other_id = int(keep[0]["id"]), int(other[0]["id"])
    people.merge(store, "Suresh", "Suresh Kumar")
    # the folded record's own clock keeps running after the merge
    store.db.execute("UPDATE people SET last_spoke = ? WHERE id = ?",
                     (newer, other_id))
    store.db.commit()
    assert store.last_contact(keep_id) == newer
    assert store.last_contact(other_id) == newer
    assert store.last_contact(999999) == 0.0
    srv.stop()


def test_a_follow_up_is_due_on_its_day_and_not_before(tmp_path):
    app, srv = _app(tmp_path)
    store = app.store
    now = time.time()
    got = people.follow_up(store, "Suresh", "ask about the deposit",
                           now + 2 * DAY)
    assert not got.get("error"), got
    assert people.due(store, now) == []
    due = people.due(store, now + 3 * DAY)
    assert len(due) == 1
    assert due[0]["person"] == "Suresh"
    assert due[0]["text"] == "ask about the deposit"
    assert due[0]["last_contact"] == 0.0
    srv.stop()


def test_a_closed_follow_up_stops_being_due_and_the_fact_stays(tmp_path):
    app, srv = _app(tmp_path)
    store = app.store
    now = time.time()
    pid = people.ensure(store, "Suresh")
    people.touch(store, pid, now - 6 * DAY)
    people.follow_up(store, "Suresh", "ask about the deposit", now - DAY)
    assert len(people.due(store, now)) == 1
    got = people.close_follow_up(store, "Suresh")
    assert got.get("person") == "Suresh"
    assert people.due(store, now) == []
    kinds = [f["kind"] for f in people.facts(store, pid)]
    assert "follow_up" in kinds          # the record still says it happened
    srv.stop()


def test_the_brief_carries_what_is_due_with_the_last_contact(tmp_path):
    app, srv = _app(tmp_path)
    store = app.store
    now = time.time()
    pid = people.ensure(store, "Suresh")
    people.touch(store, pid, now - 4 * DAY)
    people.follow_up(store, "Suresh", "ask about the deposit", now - DAY)
    groups = brief.sections(app, now)
    assert groups["due"], groups
    assert groups["due"][0].startswith("Suresh: ask about the deposit")
    assert "last spoke 4 days ago" in groups["due"][0]
    text = brief.build(app, now)
    assert "Come back to:" in text
    assert "ask about the deposit" in text
    srv.stop()


def test_the_tool_sets_a_follow_up_from_the_day_he_named(tmp_path):
    app, srv = _app(tmp_path)
    # A TEST THAT FAILS ON A CALENDAR DAY IS A TEST THAT GETS IGNORED (12-18):
    # "friday" resolved to today whenever this ran on a Friday, so the follow-up
    # was due and the "not due yet" assertion below was false - a red that said
    # nothing about the product. Name tomorrow, whatever day this runs on.
    _today = datetime.date.today()
    _named = (_today + datetime.timedelta(days=1)).strftime("%A").lower()
    said = f"remind me to ask Suresh about the deposit on {_named}"
    got = _tool(app, _said=said, op="followup", name="Suresh",
                text="ask about the deposit", due=_named)
    assert got.startswith("Follow-up set: Suresh"), got
    assert "ask about the deposit" in got
    now = time.time()
    today = datetime.date.today()
    ahead = [d for _, d in dates.resolve(_named, today) if d > today]
    day = sorted(ahead)[0]
    assert people.due(app.store, now) == []        # not today, whatever today is
    rows = people.due(app.store, now + 7 * DAY)    # ... is the day he named
    assert len(rows) == 1
    assert time.strftime("%a %d %b", time.localtime(rows[0]["due"])) == \
        time.strftime("%a %d %b", time.localtime(
            datetime.datetime.combine(day, datetime.time(9, 0)).timestamp()))
    srv.stop()


def test_the_tool_refuses_a_follow_up_he_did_not_ask_for(tmp_path):
    app, srv = _app(tmp_path)
    got = _tool(app, _said="remind me to ask about the deposit on friday",
                op="followup", name="Suresh", text="ask about the deposit",
                due="friday")
    assert got.startswith("error: he did not name that person"), got
    assert people.due(app.store, time.time() + 30 * DAY) == []
    assert people.find(app.store, "Suresh")[0] == []
    srv.stop()


def test_no_day_is_read_so_his_words_are_kept_and_nothing_is_scheduled(
        tmp_path):
    app, srv = _app(tmp_path)
    said = "remind me to ask Suresh about the deposit at some point"
    got = _tool(app, _said=said, op="followup", name="Suresh",
                text="ask about the deposit")
    assert got.startswith("Follow-up noted, no day set: Suresh"), got
    assert "could not read a day" in got
    assert people.due(app.store, time.time() + 60 * DAY) == []
    pid = people.find(app.store, "Suresh")[0][0]["id"]
    kept = [f for f in people.facts(app.store, int(pid))
            if f["kind"] == "follow_up"]
    assert len(kept) == 1
    assert "day as he said it" in kept[0]["text"]
    assert said[:40] in kept[0]["text"]
    assert not kept[0]["due"]
    srv.stop()


def test_two_days_are_not_guessed_at(tmp_path):
    app, srv = _app(tmp_path)
    said = "remind me to ask Suresh about the deposit on friday or monday"
    got = _tool(app, _said=said, op="followup", name="Suresh",
                text="ask about the deposit", due="friday or monday")
    assert got.startswith("Follow-up noted, no day set: Suresh"), got
    assert "more than one day" in got
    assert people.due(app.store, time.time() + 60 * DAY) == []
    srv.stop()


def test_asking_about_a_person_says_what_is_due(tmp_path):
    app, srv = _app(tmp_path)
    store = app.store
    now = time.time()
    pid = people.ensure(store, "Suresh")
    people.touch(store, pid, now - 3 * DAY)
    people.follow_up(store, "Suresh", "ask about the deposit", now - DAY)
    got = _tool(app, op="ask", name="Suresh", want="due")
    assert got.startswith("Come back to: Suresh: ask about the deposit"), got
    assert "last spoke 3 days ago" in got
    assert _tool(app, op="due").startswith("Come back to: Suresh")
    other = _tool(app, op="ask", name="Nobody", want="due")
    assert "no record" in other.lower()
    srv.stop()


def test_the_same_follow_up_said_twice_is_one_line(tmp_path):
    app, srv = _app(tmp_path)
    store = app.store
    now = time.time()
    first = people.follow_up(store, "Suresh", "ask about the deposit",
                             now + DAY)
    again = people.follow_up(store, "Suresh", "ask about the deposit",
                             now + DAY)
    assert again.get("same") is True
    assert again["id"] == first["id"]
    rows = [f for f in people.facts(store, people.find(store, "Suresh")[0][0]["id"])
            if f["kind"] == "follow_up"]
    assert len(rows) == 1                       # one row, not two
    assert len(people.due(store, now + 2 * DAY)) == 1
    srv.stop()


def test_restating_it_for_another_day_replaces_the_day_and_says_which(
        tmp_path):
    app, srv = _app(tmp_path)
    store = app.store
    now = time.time()
    first = people.follow_up(store, "Suresh", "ask about the deposit",
                             now + DAY)
    moved = people.follow_up(store, "Suresh", "ask about the deposit",
                             now + 4 * DAY)
    assert moved.get("replaced")
    assert abs(float(moved["replaced"]) - float(first["due"])) < 60
    assert abs(float(moved["due"]) - (now + 4 * DAY)) < 60
    rows = [f for f in people.facts(store, people.find(store, "Suresh")[0][0]["id"])
            if f["kind"] == "follow_up"]
    assert len(rows) == 1                       # replaced, not added
    due = people.due(store, now + 5 * DAY)
    assert len(due) == 1 and abs(float(due[0]["due"]) - (now + 4 * DAY)) < 60
    srv.stop()


def test_the_tool_says_already_set_and_moved(tmp_path):
    app, srv = _app(tmp_path)
    said = "remind me to ask Suresh about the deposit on friday"
    got = _tool(app, _said=said, op="followup", name="Suresh",
                text="ask about the deposit", due="friday")
    assert got.startswith("Follow-up set: Suresh"), got
    again = _tool(app, _said=said, op="followup", name="Suresh",
                  text="ask about the deposit", due="friday")
    assert again.startswith("Already set: "), again
    assert "Nothing changed" in again
    moved = _tool(app, _said="remind me to ask Suresh about the deposit on monday",
                  op="followup", name="Suresh",
                  text="ask about the deposit", due="monday")
    assert moved.startswith("Moved: "), moved
    assert "It was " in moved
    srv.stop()


def test_the_front_door_stores_the_follow_up(tmp_path):
    """Through app.handle, the way he actually says it: the scripted model
    calls the person tool, and the fact has to land with the day he named.
    Every other test here calls people.follow_up directly, which is why none
    of them could have noticed a front path that never reached the tool."""
    # person lives in the "people" group, which the front block leaves off,
    # so the turn asks for the group before it asks for the tool - the same
    # use_toolsets call the front prompt tells it to make. Without it the
    # call is refused and this test would measure the group, not the door.
    people_on = sorted(tools.front_default_toolsets() | {"people"})
    script = {"front": [
        {"tool_calls": [("use_toolsets", {"enable": people_on})]},
        {"tool_calls": [("person", {"op": "followup", "name": "Suresh",
                                    "text": "ask about the deposit",
                                    "due": "friday"})]},
        {"content": "Set."},
    ]}
    app, srv = make_app(tmp_path, script)
    app.tg.owner_id = 42

    async def go():
        await app.handle({"text": "remind me to ask Suresh about the "
                                  "deposit on friday", "message_id": 1})
        await asyncio.sleep(0.4)
    _run(go())
    found = people.find(app.store, "Suresh")[0]
    assert found, "no person row after a real turn"
    rows = [f for f in people.facts(app.store, int(found[0]["id"]))
            if f["kind"] == "follow_up"]
    assert rows, "the follow-up never reached the record through the front door"
    today = datetime.date.today()
    day = sorted(d for _, d in dates.resolve("friday", today) if d >= today)[0]
    want = datetime.datetime.combine(day, datetime.time(9, 0)).timestamp()
    assert abs(float(rows[0]["due"]) - want) < 60
    srv.stop()


def test_the_people_tools_live_in_a_group_not_on_the_front_block(tmp_path):
    """The record, the words to one person and the group tools are a toolset
    of their own: a pinned run that does not name them does not carry them."""
    from solus import tools as T
    assert T.TOOLSETS["people"] == {"person", "send_person", "group_digest",
                                    "group_memory", "group_state"}
    for name in ("person", "send_person", "group_digest", "group_memory",
                 "group_state"):
        assert name not in T.UNGROUPED_OK, name
    ctx = tools.ToolContext(None, None)
    ctx.enabled_toolsets = {"files", "web"}
    assert not T.tool_allowed("person", ctx)
    ctx.enabled_toolsets = {"files", "people"}
    assert T.tool_allowed("person", ctx)
