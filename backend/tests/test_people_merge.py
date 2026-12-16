"""Two names, one person, and the way back: a merge keeps every fact with
its source, a split puts the records back, the brief carries open threads,
and a card renders on an instance with no config attached.
"""
import asyncio

from solus import agent as ag
from solus import brief, people, tools
from test_core import make_app


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "Noted."}]})
    return app, srv


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=30))


def _say(app, text, mid=1):
    async def go():
        await app.handle({"text": text, "message_id": mid})
        await asyncio.sleep(0.2)
    _run(go())


def _tool(app, said="", **args):
    ctx = tools.ToolContext(app.cfg, app.store)
    ctx.is_worker = False

    async def go():
        tok = ag._TURN_TEXT.set(said)
        try:
            return await tools.run_tool("person", args, ctx, app)
        finally:
            ag._TURN_TEXT.reset(tok)
    return _run(go())


def test_a_merge_keeps_every_fact_with_its_source(tmp_path):
    app, srv = _app(tmp_path)
    _say(app, "I'll send Suresh the invoice tonight", 1)
    _say(app, "talked to Suresh Kumar about the deposit", 2)
    assert len(people.find(app.store, "Suresh")[0]) == 1
    got = _tool(app, "Suresh and Suresh Kumar are the same person",
                op="merge", name="Suresh", to="Suresh Kumar")
    assert got.startswith("Merged: Suresh Kumar is now part of Suresh")
    # one record answers under either name
    assert len(people.find(app.store, "Suresh Kumar")[0]) == 1
    assert people.find(app.store, "Suresh Kumar")[0][0]["id"] == \
        people.find(app.store, "Suresh")[0][0]["id"]
    # both facts survive, each with the source it came with
    asked = _tool(app, op="ask", name="Suresh Kumar")
    assert "the invoice tonight" in asked
    assert "the deposit" in asked
    assert asked.count("from his message") == 2
    # the open thread now names the keeper
    threads = people.open_threads(app.store)
    assert [t["person"] for t in threads] == ["Suresh"]
    srv.stop()


def test_a_split_puts_the_records_back(tmp_path):
    app, srv = _app(tmp_path)
    _say(app, "I'll send Suresh the invoice tonight", 1)
    _say(app, "talked to Suresh Kumar about the deposit", 2)
    _tool(app, "Suresh and Suresh Kumar are the same person",
          op="merge", name="Suresh", to="Suresh Kumar")
    got = _tool(app, "no, Suresh Kumar is someone else",
                op="split", name="Suresh")
    assert got.startswith("Split: Suresh and Suresh Kumar are separate")
    # each record holds exactly what it held before the merge
    mine = _tool(app, op="ask", name="Suresh", want="owe")
    assert "the invoice tonight" in mine
    theirs = _tool(app, op="ask", name="Suresh Kumar")
    assert "the deposit" in theirs
    assert "the invoice tonight" not in theirs
    assert [t["person"] for t in people.open_threads(app.store)] == ["Suresh"]
    srv.stop()


def test_a_merge_needs_him_to_name_both_people(tmp_path):
    app, srv = _app(tmp_path)
    _say(app, "I'll send Suresh the invoice tonight", 1)
    people.ensure(app.store, "Suresh Kumar")
    got = _tool(app, "merge them", op="merge", name="Suresh",
                to="Suresh Kumar")
    assert got.startswith("error: he did not name that person")
    assert len(people.find(app.store, "Suresh")[0]) == 1
    assert not people.find(app.store, "Suresh")[0][0]["merged_into"]
    srv.stop()


def test_the_brief_carries_open_threads_and_nothing_when_empty(tmp_path):
    app, srv = _app(tmp_path)
    assert "Owed to people" not in brief.build(app)
    _say(app, "I'll send Suresh the invoice tonight", 1)
    text = brief.build(app)
    assert "Owed to people:" in text
    assert "- Suresh: send Suresh the invoice tonight" in text
    srv.stop()


def test_a_card_renders_on_an_instance_with_no_config(tmp_path):
    from solus.agent import Solus
    a = object.__new__(Solus)
    a.trace = lambda *a_, **k: None
    a._emit_app = lambda *a_, **k: None
    a.pending_approvals = {}
    sent = []

    class TG:
        async def send(self, text, buttons=None, reply_to=None):
            sent.append(text)
            return 1
    a.tg = TG()

    async def go():
        t = asyncio.create_task(a._ask_approval(7, "rm -rf build", "shell:rm"))
        await asyncio.sleep(0.05)
        pend = next(iter(a.pending_approvals.values()))
        assert pend["expires"] > 0
        pend["granted"] = True
        pend["event"].set()
        return await t
    assert _run(go()) is True
    assert "rm -rf build" in sent[0]
