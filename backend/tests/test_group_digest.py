"""What he missed in a group: decided, asked, open - quoted, and only from
what it was present for.
"""
import asyncio
import re
import time

from stick import groups, tools
from stick.telegram import Telegram
from test_core import make_app

OWNER, RAHUL, PRIYA = 42, 77, 88
CHAT = -1001234
TITLE = "Badminton"


def _body(text):
    """What the block says, without the envelope: group chatter is handed to
    the model wrapped as untrusted data (row 132, 12-17), and these tests are
    about the words in it."""
    m = re.search(r'<untrusted\b[^>]*>\n(.*)\n</untrusted>\s*$', str(text),
                  re.S)
    return m.group(1) if m else str(text)


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=60))


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok."}]})
    app.tg.owner_id = OWNER
    return app, srv


def _feed(app, lines):
    """Every line through the real poll path, so the log is written the way
    production writes it: (seconds_ago, sender_id, name, text)."""
    now = time.time()
    updates = []
    for i, (ago, uid, name, text) in enumerate(lines, 1):
        updates.append({"update_id": i, "message": {
            "message_id": i, "text": text, "date": int(now - ago),
            "from": {"id": uid, "first_name": name},
            "chat": {"id": CHAT, "type": "supergroup", "title": TITLE}}})

    async def post(method, **kw):
        if method == "getUpdates":
            u, updates[:] = updates[:], []
            return u
        raise AssertionError(method)
    groups.enable(app.store, CHAT, title=TITLE, triggers=[RAHUL, PRIYA])
    tg = Telegram("tok", [OWNER], app.store)
    tg.bot_username = "solusbot"
    tg._post = post
    _run(tg.poll())


def _digest(app, **args):
    ctx = tools.ToolContext(app.cfg, app.store)

    async def go():
        return await tools.run_tool("group_digest", args, ctx, app)
    return _run(go())


def test_the_digest_is_decided_then_asked_then_open_quoted(tmp_path):
    app, srv = _app(tmp_path)
    _feed(app, [
        (3600, RAHUL, "Rahul", "let's book court 3 for saturday"),
        (3500, PRIYA, "Priya", "can you bring the net?"),
        (3400, RAHUL, "Rahul", "yes I will get the net"),
        (3300, RAHUL, "Rahul", "who has the keys?"),
    ])
    got = _body(_digest(app, name="Badminton", hours=2))
    lines = got.splitlines()
    assert lines[0].startswith(f"{TITLE}, since ")
    assert "Decided:" in lines
    assert '- "let\'s book court 3 for saturday" - Rahul, ' in got
    assert "Asked of you:" in got
    assert '- "can you bring the net?" - Priya, ' in got
    assert "Still open:" in got
    assert '- "who has the keys?" - Rahul, ' in got
    # the order the row asks for
    assert got.index("Decided:") < got.index("Asked of you:") < \
        got.index("Still open:")
    srv.stop()


def test_a_quiet_group_is_one_line(tmp_path):
    app, srv = _app(tmp_path)
    _feed(app, [(7200, RAHUL, "Rahul", "let's book court 3")])
    got = _body(_digest(app, name="Badminton", hours=1))
    assert got.startswith("Nothing since ")
    assert got.endswith(f"in {TITLE}.")
    assert len(got.splitlines()) == 1          # one line, not a report
    srv.stop()


def test_it_says_when_it_was_not_in_the_chat(tmp_path):
    app, srv = _app(tmp_path)
    _feed(app, [(600, RAHUL, "Rahul", "let's book court 3")])
    got = _digest(app, name="Badminton", hours=4)
    assert "I was only in this chat from " in got
    assert "anything before that I did not see" in got
    srv.stop()


def test_a_hole_in_presence_is_named(tmp_path):
    app, srv = _app(tmp_path)
    _feed(app, [(3600, RAHUL, "Rahul", "let's book court 3")])
    now = time.time()
    for ago in (3000, 2900, 2800):          # beats, then a 40 minute hole
        app.store.presence_add(now - ago)
    for ago in (400, 300, 200):
        app.store.presence_add(now - ago)
    got = _digest(app, name="Badminton", hours=2)
    assert "I was not connected " in got
    assert "may have missed what was said then" in got
    srv.stop()


def test_a_group_it_does_not_know_and_a_name_that_matches_two(tmp_path):
    app, srv = _app(tmp_path)
    _feed(app, [(60, RAHUL, "Rahul", "let's book court 3")])
    assert _digest(app, name="Chess").startswith(
        "error: I am not in a group called Chess")
    groups.enable(app.store, -1009999, title="Badminton 2", triggers=[])
    got = _digest(app, name="Badminton")
    assert got.startswith("error: which one: Badminton, Badminton 2")
    srv.stop()


def test_the_digest_acts_on_nothing(tmp_path):
    app, srv = _app(tmp_path)
    _feed(app, [
        (600, RAHUL, "Rahul", "let's book court 3"),
        (500, PRIYA, "Priya", "can you bring the net?"),
        (400, RAHUL, "Rahul", "who has the keys?"),
    ])
    before = (app.store.db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0],
              app.store.db.execute(
                  "SELECT COUNT(*) FROM reminders").fetchone()[0],
              app.store.db.execute(
                  "SELECT COUNT(*) FROM messages").fetchone()[0],
              app.store.db.execute(
                  "SELECT COUNT(*) FROM schedules").fetchone()[0])
    _digest(app, name="Badminton", hours=2)
    after = (app.store.db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0],
             app.store.db.execute(
                 "SELECT COUNT(*) FROM reminders").fetchone()[0],
             app.store.db.execute(
                 "SELECT COUNT(*) FROM messages").fetchone()[0],
             app.store.db.execute(
                 "SELECT COUNT(*) FROM schedules").fetchone()[0])
    assert after == before
    srv.stop()


def test_only_this_groups_rows_are_read_and_none_of_his_private_ones(tmp_path):
    app, srv = _app(tmp_path)
    _feed(app, [(600, RAHUL, "Rahul", "let's book court 3")])
    # another group's line, and one of his own private facts
    app.store.group_log_add(-1007777, 9, RAHUL, "Rahul",
                            "the chess club is cancelled")
    ctx = tools.ToolContext(app.cfg, app.store)
    _run(tools.run_tool("remember", {"kind": "fact",
                                     "text": "my locker code is 4417"}, ctx,
                        app))
    got = _digest(app, name="Badminton", hours=2)
    assert "court 3" in got
    assert "chess club" not in got
    assert "4417" not in got
    srv.stop()


# group_digest lives in the "people" group, which the front block leaves off
# (five names used a few times a day are not worth their bytes and slots on
# every turn), so the turn asks for the group before it asks for the digest -
# the same one use_toolsets call the front prompt tells it to make.
PEOPLE_ON = sorted(tools.front_default_toolsets() | {"people"})


def test_he_asks_from_his_own_chat_and_the_digest_runs(tmp_path):
    app, srv = make_app(tmp_path, {"front": [
        {"tool_calls": [("use_toolsets", {"enable": PEOPLE_ON})]},
        {"tool_calls": [("group_digest", {"name": "Badminton"})]},
        {"content": "Here is what you missed."},
    ]})
    app.tg.owner_id = OWNER
    _feed(app, [(600, RAHUL, "Rahul", "let's book court 3")])

    async def go():
        await app.handle({"text": "what did I miss in Badminton",
                          "message_id": 1})
        await asyncio.sleep(0.3)
    _run(go())
    # the tool ran for that group: its cursor is written, and nothing else
    assert app.store.kv_get(f"group_digest_at:{CHAT}")
    assert any("Here is what you missed." in b for k, b in app.tg.sent
               if k == "text")
    srv.stop()
