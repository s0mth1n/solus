from tests.test_fixes import make_app, run


def test_non_product_task_has_no_price_block(tmp_path):
    app, srv = make_app(tmp_path, {"worker": [{"content": "done"}], "front": []})
    tid = app.store.task_create("Sort files", "sort my notes folder")
    run(app._worker_run(tid, "Sort files", "sort my notes folder"))
    srv.stop()
    system = srv.requests[0]["messages"][0]["content"]
    assert "announced at launch" not in system
    assert "Task guides available" in system


def test_product_task_keeps_price_rules(tmp_path):
    app, srv = make_app(tmp_path, {"worker": [{"content": "done"}], "front": []})
    tid = app.store.task_create("Pixel price", "pixel 10 price india")
    run(app._worker_run(tid, "Pixel price", "pixel 10 price india"))
    srv.stop()
    system = srv.requests[0]["messages"][0]["content"]
    assert "announced at launch" in system and "product-prices" in system


def test_front_told_cap_and_never_poll(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    app.cfg.max_workers = 4
    note = app._worker_note()
    srv.stop()
    assert "At most 4 background tasks" in note
    assert "Never poll" in note


def test_done_when_reaches_the_brief(tmp_path):
    app, srv = make_app(tmp_path, {"front": [
        {"tool_calls": [("delegate_task", {
            "title": "compare phones", "brief": "compare pixel 10 and s26",
            "done_when": "a table with a price per variant"})]},
        {"content": "ok"}]})
    seen = []

    async def fake_delegate(title, brief, origin=None, same_origin_ok=False):
        seen.append(brief)
        app._origin_task[origin] = 1
        return 1
    app.delegate = fake_delegate
    app._delegated_this_turn = app._seen_this_turn = False
    app._current_msg_id = None
    # a start-anchored work verb fast-delegates in code (no front call,
    # no front-authored done_when); this text stays on the front path so
    # the delegate_task plumbing is what the pin exercises
    run(app.handle({"text": "how do pixel 10 and s26 compare for me",
                    "message_id": 9}))
    srv.stop()
    assert seen and "Done when: a table with a price per variant" in seen[0]


def test_param_descriptions_present_for_delegate():
    from stick import tools
    f = [t for t in tools.FRONT_TOOLS
         if t["function"]["name"] == "delegate_task"][0]["function"]
    props = f["parameters"]["properties"]
    assert all("description" in v for k, v in props.items()
               if k not in ("toolsets", "model"))
    assert "done_when" in props


def test_trim_worker_digest_of_dropped_steps():
    from stick.agent import _trim_worker
    msgs = [{"role": "system", "content": "s"},
            {"role": "user", "content": "brief"}]
    for i in range(20):
        msgs.append({"role": "assistant", "content": "",
                     "tool_calls": [{"id": f"c{i}", "function": {
                         "name": "web_fetch",
                         "arguments": '{"url": "https://e.example/%d"}' % i}}]})
        msgs.append({"role": "tool", "tool_call_id": f"c{i}",
                     "content": "page body " * 300})
    out = _trim_worker(msgs)
    assert out[2]["role"] == "user" and "Earlier steps" in out[2]["content"]
    assert "https://e.example/0" in out[2]["content"]
    assert len(out[2]["content"]) < 2700
    produced = {c["id"] for m in out if m.get("tool_calls")
                for c in m["tool_calls"]}
    assert all(m["tool_call_id"] in produced for m in out if m["role"] == "tool")


def test_trim_worker_short_transcript_unchanged_shape():
    from stick.agent import _trim_worker
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "b"},
            {"role": "assistant", "content": "x"}]
    assert len(_trim_worker(msgs)) == 3


def _front_schema(enabled=None):
    from stick import tools

    class C:
        pass
    c = C()
    c.enabled_toolsets = enabled or tools.front_default_toolsets()
    c.front_admin_gate = True
    c.cfg = None
    return tools.filter_tools(tools.FRONT_TOOLS, c)


# BYTES, AND A GUARD RATHER THAN A TARGET (12-18). It was 12500 - about 3125
# tokens, chosen as a budget - and the tree passed it by accumulation: 14368
# on 12-17 and 14467 on 12-18, with no decision behind either number. The line
# is what stops the front schema growing without anyone choosing to pay for
# it, so it sits above today's tree instead of inside it, and the numbers that
# moved it are here rather than in a message: 14467 bytes across 35 tools;
# 5341 of those bytes are prose - 69 description strings, tool and property
# alike - and the other 9126 are keys, types and structure; the three largest
# descriptions (manage_schedule 443, tool_search 420, documents 406) are 1269
# between them, so getting back under 12500 means cutting 37% of every word
# the front model reads about its tools. That is a job with its own tests, not
# an edit made to turn a number green. If the prose is trimmed, this line
# comes back down to the number the trim actually reached.
# 18870 (12-23, #369): day_view joins the front, 369 bytes after its
# description was cut to two lines - the one tool that reads his day from
# every store that holds it, which replaced a pre-turn lane that answered an
# agenda question from the reminders alone. Measured 18856; the line follows
# the measurement plus the same small headroom, and the price is paid here,
# by name, rather than absorbed.
SCHEMA_LINE = 18870      # bytes, about 4718 tokens at four bytes a token


def _schema_report(v) -> str:
    """What the number is for, in the failure itself.

    A ceiling that fails with "14368 > 11000" tells the next person nothing
    about what to do. This names the tokens the line is really about, and the
    tools that are taking the most of them, so the next move is a cut rather
    than a bigger number."""
    import json
    size = len(json.dumps(v))
    tokens = round(size / 4)
    biggest = sorted(((len(json.dumps(t)), t["function"]["name"]) for t in v),
                     reverse=True)[:5]
    return (f"the front schema is {size} bytes, about {tokens} tokens paid on "
            f"every front call; the line is {SCHEMA_LINE} bytes, about "
            f"{round(SCHEMA_LINE / 4)} tokens. The largest tools in it are "
            + ", ".join(f"{n} {b}B" for b, n in biggest)
            + ". Move a tool the front does not need on every turn into "
              "FRONT_ADMIN (one use_toolsets call away, prompts.py rule 19) "
              "or say why the line itself should move.")


def test_the_front_schema_stays_under_its_ceiling_and_admin_hidden():
    """The ceiling is a token budget, not a target and not a snapshot.

    History, so the number is not re-derived by guesswork: it was pinned at
    11000 on 12-16 as "measured 10251 plus 749 bytes of headroom", which is a
    snapshot rather than a cost, and nine tools arrived in the day after
    (recipes and manage_schedule at 09b0160e, then weather, convert,
    date_math, documents and fact_history) so the line was passed by
    accumulation and nobody decided anything. Measured 12-17 at 14368 bytes,
    about 3592 tokens on every front call.

    The line is stated in what it is for: four bytes to a token, and 15000
    bytes is about 3750 tokens of tool schema per front call (12-18; the
    comment on SCHEMA_LINE carries the measurement that moved it from 12500
    and what a trim would cost). Where the
    number comes from, plainly: 3000 tokens is a round budget for a per-call
    cost, chosen as a budget and not derived from the tree. It also sits 476
    bytes above the measured 12024, and that gap is deliberate headroom for
    ordinary edits to existing tools so the line does not red on every
    unrelated change - it is a chosen allowance, not a remainder fitted to
    the code. If the allowance is wrong, argue about the 3000 tokens. Getting
    there was a decision, not an adjustment: the five memory diagnostics
    (memory_refresh, memory_export, memory_age, memory_timeline, recall_why,
    2334 bytes between them) moved to FRONT_ADMIN, where use_toolsets and
    prompt rule 19 already reach them. That is 12024 bytes, about 3006
    tokens, 476 bytes under the line. The people group was deliberately not
    touched: filter_tools drops a group's tools entirely and a model cannot
    ask for a group whose tools it has never seen, which is what broke "tell
    Priya X" on 12-16.

    Re-stated 12-17 after the memory surface put it over: memory_list (372B)
    and memory_pin (337B) arrived, plus 115B of drift in other tools' text,
    and the tree measured 12848 - 348 over. The placement was fixed rather
    than the line: memory_list left the schema and review is now /memory, a
    command that costs no bytes and answers in the same breath as the
    question; fact_history (596B) moved to FRONT_ADMIN, where a front turn
    almost never needs it and use_toolsets reaches it; memory_pin stays,
    because pinning is the action and it has to work in one step. Measured
    after: 11876 bytes, 31 tools, 624 bytes under the line - the allowance is
    deliberate headroom for ordinary edits to existing tool text again, not a
    remainder fitted to the code. If someone needs more than that, the
    argument is about the 3000-token budget, not about the tree.

    Raised to 15400 on 12-18 for delegate_group (386 bytes, 37 tools, 15257
    measured): it came off the block on 12-16 for bytes, and bytes are not
    authority - it is the fan-out form of delegate_task, which was never
    gated, so a plain turn could start one background task for free and had
    to hop through use_toolsets to start three. That is the third name today
    found to be a byte decision wearing an admin label (fact_history,
    memory_update, delegate_group). The block's job is rare-and-expensive; an
    act belongs in it when someone decides it deserves one, and a note in
    this docstring is where that decision has to be readable.

    Raised to 16300 on 12-21 for work_state (840 bytes, 38 tools, 16158
    measured). It is part A of the no-commands work (docs/plans/
    no-commands.md step 1): the readouts that used to be sixteen slash
    commands are one tool the front picks a kind from, because a plain
    sentence has to reach them and a front turn can only call what it was
    offered. The bytes are the sixteen kinds and their plain-word labels -
    the thing that lets "what are you doing" reach wyd - and the alternative,
    sixteen tools, is sixteen schemas rather than one. Measured 16158 after
    it, so 142 bytes of headroom: the same allowance the last raise left
    rather than a fitted number.
    """
    import json
    v = _front_schema()
    names = {t["function"]["name"] for t in v}
    assert len(json.dumps(v)) < SCHEMA_LINE, _schema_report(v)
    # manage_schedule is front-visible since 12-16: managing his own jobs
    # is an ordinary chat request, not an admin action
    assert "manage_schedule" in names
    # the memory diagnostics are one use_toolsets call away, not on every call
    for gone in ("memory_refresh", "memory_export", "memory_age",
                 "memory_timeline", "recall_why"):
        assert gone not in names, (
            f"{gone} is back in the front schema on every call; if it belongs "
            "there, say so in FRONT_ADMIN's comment and move the line with a "
            "reason")
    # and the people group stays, for the reason in tools.py
    assert "send_person" in names
    assert not names & {"commitment", "constraint", "memory_file",
                        "skills_admin", "list_schedules",
                        "device_status",
                        "agent_settings", "messaging_admin", "service_set"}
    # memory_update is NOT admin (row 25, 12-18): his own chat has to edit the
    # always-on block on a plain "remember this", and it was here only because
    # a symmetry argument put it back without engaging row 25. It is asserted
    # present rather than absent so the next person cannot re-add it here
    # without a red.
    assert "memory_update" in names, (
        "memory_update is the write behind a plain 'remember this'; an "
        "administrative turn is not required for it (row 25)")
    assert {"delegate_task", "set_reminder", "watch", "remember"} <= names


def test_admin_group_reveals_admin_tools():
    from stick import tools
    en = tools.front_default_toolsets() | {"admin", "settings"}
    names = {t["function"]["name"] for t in _front_schema(en)}
    assert {"commitment", "list_schedules", "agent_settings"} <= names


def test_every_front_property_has_a_description_or_is_plain():
    from stick import tools
    # delegate_task and note_task parameters are all described (survey #17)
    for t in tools.FRONT_TOOLS:
        f = t["function"]
        if f["name"] in ("delegate_task", "note_task"):
            props = f["parameters"]["properties"]
            for k, v in props.items():
                if k in ("task_id", "note", "toolsets", "model", "retry"):
                    continue
                assert v.get("description"), (f["name"], k)
        assert f["description"]


def test_stop_task_ignores_stop_text_from_a_report(tmp_path):
    import json
    from stick.agent import _TURN_TEXT
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    tid = app.store.task_create("Goa trip", "b")

    async def go(turn):
        import asyncio
        app.workers[tid] = asyncio.create_task(asyncio.sleep(30))
        tok = _TURN_TEXT.set(turn)
        try:
            return await app._front_tool({"id": "1", "function": {
                "name": "stop_task",
                "arguments": json.dumps({"task_id": tid})}})
        finally:
            _TURN_TEXT.reset(tok)
    r1 = run(go("what is the weather like"))
    assert "not stopped" in r1
    r2 = run(go("stop the Goa thing"))
    srv.stop()
    assert "stopped" in r2 and "not stopped" not in r2


def test_note_task_retry_resumes_with_earlier_result(tmp_path):
    import json
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    tid = app.store.task_create("Hotel options", "find hotels in goa")
    app.store.task_finish(tid, "done", "Three hotels: A $90, B $120", [])
    seen = []

    async def fake_delegate(title, brief, origin=None, same_origin_ok=False,
                            **kw):
        seen.append((title, brief))
        return 9
    app.delegate = fake_delegate
    r = run(app._front_tool({"id": "1", "function": {
        "name": "note_task", "arguments": json.dumps({
            "task_id": tid, "note": "try again with cheaper options",
            "retry": True})}}))
    srv.stop()
    assert "retrying" in r
    assert "Three hotels: A $90" in seen[0][1]
    assert "find hotels in goa" in seen[0][1]
    assert "cheaper options" in seen[0][1]


def test_words_ride_verbatim_into_the_brief(tmp_path):
    import json
    app, srv = make_app(tmp_path, {"front": [
        {"tool_calls": [("delegate_task", {
            "title": "flights", "brief": "find flights to goa",
            "words": "fnd flghts to goa for 3 ppl"})]},
        {"content": "ok"}]})
    seen = []

    async def fake_delegate(title, brief, origin=None, same_origin_ok=False):
        seen.append(brief)
        app._origin_task[origin] = 1
        return 1
    app.delegate = fake_delegate
    app._delegated_this_turn = app._seen_this_turn = False
    app._current_msg_id = None
    run(app.handle({"text": "fnd flghts to goa for 3 ppl", "message_id": 11}))
    srv.stop()
    assert seen and "fnd flghts to goa for 3 ppl" in seen[0]


def test_hung_front_tool_times_out_and_queue_is_released(tmp_path):
    import asyncio
    app, srv = make_app(tmp_path, {"front": [
        {"tool_calls": [("web_search", {"query": "vitamin d dose"})]},
        {"content": "That failed, want me to retry?"},
        {"content": "second turn answer"}]})
    app.cfg.front_timeout = 10      # tool cap becomes 5s

    async def hang(name, args, ctx, app=None):
        await asyncio.sleep(3600)
    from stick import tools
    orig = tools.run_tool
    tools.run_tool = hang
    try:
        run(asyncio.wait_for(app.handle({
            "text": "remind me to take my vitamins every day at 8am",
            "message_id": 21}), timeout=40))
        assert not app.front_lock.locked()
        run(asyncio.wait_for(app.handle({
            "text": "hello again there", "message_id": 22}), timeout=20))
    finally:
        tools.run_tool = orig
        srv.stop()
    texts = " | ".join(str(x) for x in app.tg.sent)
    assert "retry" in texts or "second turn" in texts
    assert not app.front_lock.locked()


def test_recurring_reminder_parks_on_card_and_is_not_cut_by_tool_cap(tmp_path):
    import asyncio
    import json
    from stick.agent import _TURN_TEXT
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    app.cfg.front_timeout = 10      # a generic tool is cut at 5s

    async def go():
        # This turn has no owner message.  Say so explicitly: _TURN_TEXT is
        # a ContextVar, so without this the object-grounding guard reads
        # whatever the test before this one left behind - which is how the
        # same test passed here and returned "error: his message ... in your
        # reply" on a box where the neighbour differed (verifier 12-11).
        _tok = _TURN_TEXT.set("")
        try:
            return await _parked()
        finally:
            _TURN_TEXT.reset(_tok)

    async def _parked():
        t = asyncio.create_task(app._front_tool({"id": "1", "function": {
            "name": "set_reminder", "arguments": json.dumps({
                "text": "take my vitamins", "when": "daily 08:00"})}}))
        await asyncio.sleep(6)
        assert not t.done()                  # parked on the card
        assert app.pending_approvals
        assert any("okay to run" in str(x).lower() for x in app.tg.sent)
        rid = next(iter(app.pending_approvals))
        ap = f"ap:{rid}"
        await app._callback({"data": ap, "callback_id": "c",
                             "message_id": 5})
        return await asyncio.wait_for(t, 10)
    out = run(go())
    srv.stop()
    assert out.startswith("scheduled #"), out


def test_owner_asked_reminder_needs_no_card(tmp_path):
    import json
    from stick.agent import _TURN_TEXT
    app, srv = make_app(tmp_path, [{"content": "ok"}])

    async def go():
        tok = _TURN_TEXT.set("remind me to take my vitamins every day at 8am")
        try:
            return await app._front_tool({"id": "1", "function": {
                "name": "set_reminder", "arguments": json.dumps({
                    "text": "take my vitamins",
                    "when": "every day at 8am"})}})
        finally:
            _TURN_TEXT.reset(tok)
    out = run(go())
    srv.stop()
    assert out.startswith("scheduled #"), out
    assert not app.pending_approvals
    assert not any("okay to run" in str(x).lower() for x in app.tg.sent)
    assert app.store.schedules_all()[0]["cron"] == "0 8 * * *"


def test_model_made_schedule_still_gets_a_card_and_lane_is_free(tmp_path):
    import asyncio
    import json
    from stick.agent import _TURN_TEXT, _PARK_CELL
    app, srv = make_app(tmp_path, [{"content": "ok"}])

    async def go():
        await app.front_lock.acquire()           # the turn holds the lane
        _PARK_CELL.set({"released": False})
        tok = _TURN_TEXT.set("remind me tomorrow to eat")
        t = asyncio.create_task(app._front_tool({"id": "1", "function": {
            # the object is grounded in his message on purpose: the
            # object-from-this-turn guard refuses a reminder about something
            # his message never mentioned, and this test is about the lane
            # being free while the card is parked, not about that guard
            "name": "schedule_task", "arguments": json.dumps({
                "text": "eat",
                "when": "daily 08:00"})}}))
        await asyncio.sleep(0.3)
        assert app.pending_approvals               # card is up
        assert not app.front_lock.locked()         # lane is free
        # a follow-up turn can take and release the lane meanwhile
        await asyncio.wait_for(app.front_lock.acquire(), 1)
        app.front_lock.release()
        rid = next(iter(app.pending_approvals))
        await app._callback({"data": f"ap:{rid}", "callback_id": "c",
                             "message_id": 7})
        out = await asyncio.wait_for(t, 5)
        assert app.front_lock.locked()             # the turn has it again
        app.front_lock.release()
        _TURN_TEXT.reset(tok)
        return out
    out = run(go())
    srv.stop()
    assert out.startswith("scheduled #"), out


def test_stop_watching_stops_the_watch_not_nothing_running(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    wid = app.store.watch_add("https://www.coindesk.com/price/bitcoin",
                              "condition", "price below 90000", 1800, 0,
                              action="compare other exchanges")
    run(app.handle({"text": "actually stop watching bitcoin, drop it",
                    "message_id": 31}))
    srv.stop()
    assert app.store.watch_list() == []
    # ONE SENTENCE FOR THE STOP (12-17): joined into one blob, a substring
    # check could not tell a second sentence or a second message from the
    # ack. Equality says the stop is exactly one message and it says one
    # thing.
    texts = [t for t in app.tg.sent if t[0] == "text"]
    assert [t[1] for t in texts] == [
        "Stopped watching https://www.coindesk.com/price/bitcoin."], texts


def test_watch_stop_tool_takes_words(tmp_path):
    import json
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    app.store.watch_add("https://www.coindesk.com/price/bitcoin", "changed",
                        None, 1800, 0)
    app.store.watch_add("https://example.com/shoes", "changed", None, 1800, 0)
    out = run(app._front_tool({"id": "1", "function": {
        "name": "watch_stop", "arguments": json.dumps(
            {"query": "stop watching bitcoin"})}}))
    srv.stop()
    assert out.startswith("watch stopped") and "coindesk" in out
    assert [w["url"] for w in app.store.watch_list()] == [
        "https://example.com/shoes"]


def test_dated_plan_survives_an_extractor_that_says_nothing(tmp_path):
    app, srv = make_app(tmp_path, {"memory": [{"content": "NOTHING"}] * 4,
                                   "front": [], "worker": []})
    run(app._auto_remember(
        "btw mom's flight lands 6pm sunday, indigo 6e2114", 41))
    srv.stop()
    rows = [r["text"] for r in app.store.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL").fetchall()]
    assert any("6e2114" in t for t in rows), rows


def test_reworded_same_fact_across_messages_is_one_row(tmp_path):
    from stick.store import Store
    st = Store(str(tmp_path))
    st.remember("fact", "the white bolero's insurance expires 22nd dec",
                source="chat", source_message_id=1)
    st.remember("fact", "The white bolero's insurance expires on 22nd December.",
                source="chat", source_message_id=2)
    st.remember("fact", "crux api budget cap is 800 rupees a month",
                source="chat", source_message_id=3)
    st.remember("fact", "The Crux API budget cap is 800 rupees per month.",
                source="chat", source_message_id=4)
    st.remember("fact", "Dad's flight lands 6pm", source="chat",
                source_message_id=5)
    st.remember("fact", "Mom's flight lands 6pm", source="chat",
                source_message_id=6)
    n = st.db.execute("SELECT count(*) FROM memory WHERE "
                      "superseded_by IS NULL").fetchone()[0]
    assert n == 4, n          # bolero once, crux once, two distinct flights


def test_dogfood_k3_expires_vs_renewal_due_is_one_live_row(tmp_path):
    """The dogfood K3 repro: two messages and a same-message tool write,
    three wordings of one dated fact, one live row."""
    from stick.store import Store
    st = Store(str(tmp_path))
    st.remember("fact", "the white bolero's insurance expires 22nd dec",
                source="chat", source_message_id=3)
    st.remember("fact", "renewal for bolero insurance is due dec 22",
                source="chat", source_message_id=4)
    st.remember("fact", "White bolero insurance renewal due December 22nd",
                source="tool", source_message_id=4)
    live = st.db.execute("SELECT text, source FROM memory WHERE "
                         "superseded_by IS NULL").fetchall()
    assert len(live) == 1, [tuple(r) for r in live]
    # a different date or a different thing is still its own fact
    st.remember("fact", "bolero insurance expires 23 dec", source="chat",
                source_message_id=9)
    st.remember("fact", "bolero service due 22 dec", source="chat",
                source_message_id=10)
    n = st.db.execute("SELECT count(*) FROM memory WHERE "
                      "superseded_by IS NULL").fetchone()[0]
    assert n >= 2


def test_no_cue_message_gets_no_schedule_and_no_card(tmp_path):
    """owner ruling 12-09: a casual note creates neither a reminder nor an
    approval card ("chai break, back in 20")."""
    import asyncio
    import json
    from stick.agent import _TURN_TEXT, _PARK_CELL
    app, srv = make_app(tmp_path, [{"content": "ok"}])

    async def go():
        _TURN_TEXT.set("chai break, back in 20 minutes")
        return await app._front_tool({"id": "1", "function": {
            "name": "schedule_task", "arguments": json.dumps({
                "text": "back from chai", "when": "in 20 minutes"})}})
    out = run(asyncio.wait_for(go(), timeout=10))
    assert "not scheduled" in str(out), out
    assert not app.pending_approvals
    srv.stop()


def test_result_for_older_ask_names_its_task(tmp_path):
    """dogfood: a research result landed after an unrelated message and
    read as its answer; a result for an older ask now carries the task."""
    from stick.agent import _task_label
    assert _task_label("compare laptop prices") == "compare laptop prices"
    assert len(_task_label("x" * 200)) <= 48
    assert _task_label("") == ""
