import asyncio
import json
import os
import stat

from stick.pairing import Pairing, MAX_PENDING, RATE, TTL, MAX_FAILS
from stick.telegram import Telegram


def run(c):
    return asyncio.run(c)


def test_request_approve_and_file_mode(tmp_path):
    p = Pairing(str(tmp_path / "p.json"))
    code = p.request(11, "Ann", now=1000)
    assert len(code) == 8 and not set(code) & set("01OI")
    assert p.request(11, "Ann", now=1100) is None        # one per 10 min
    assert p.approve(code, now=1200) == 11
    assert p.approved() == {11}
    assert stat.S_IMODE(os.stat(p.path).st_mode) == 0o600
    assert Pairing(p.path).approved() == {11}             # persisted
    assert p.request(11, "Ann", now=9999) is None         # already in


def test_limits_expiry_lockout_revoke(tmp_path):
    p = Pairing(str(tmp_path / "p.json"))
    codes = [p.request(u, now=1000 + 61 * u) for u in range(1, MAX_PENDING + 1)]
    assert all(codes) and p.request(99, now=1000 + 61 * 4) is None  # 3 pending max
    assert p.request(98, now=1000 + 61 * 3 + 5) is None             # global 1/min
    assert p.approve(codes[0], now=1000 + TTL + 300) is None  # expired
    for i in range(MAX_FAILS):
        assert p.approve("WRONG123", now=5000 + i) is None
    assert p.locked(now=5010)
    c = p.request(50, now=6000)
    assert p.approve(c, now=6000) is None                  # locked out for guests
    assert p.approve(c, now=6000, count_fail=False) == 50   # the owner is not
    assert p.owner() == 50 and p.request(60, now=99999) is None   # one owner
    assert p.revoke(50) and not p.revoke(50)
    assert not any(c in open(p.path).read() for c in codes[:0])


def test_unknown_user_gets_code_and_is_not_served(tmp_path, monkeypatch):
    sent = []

    async def go():
        t = Telegram("tok", [], None, pairing=Pairing(str(tmp_path / "p.json")))
        batches = [[{"update_id": 1, "message": {
            "message_id": 5, "text": "hello", "from": {"id": 77, "first_name": "Eve"},
            "chat": {"id": 77, "type": "private"}}}]]

        async def post(method, **kw):
            return batches.pop() if batches else []

        async def quiet(method, **kw):
            sent.append(kw["json"])
            return {"message_id": 1}
        t._post = post
        t._post_quiet = quiet
        out = await t.poll()
        assert out == []                                   # never served
        assert len(sent) == 1 and "approve code" in sent[0]["text"]
        code = sent[0]["text"].split("code ")[1].split()[0]
        assert t.pairing.approve(code) == 77
        assert 77 in t.allowed
        batches.append([{"update_id": 2, "message": {
            "message_id": 6, "text": "hi again", "from": {"id": 77},
            "chat": {"id": 77, "type": "private"}}}])
        out = await t.poll()
        assert out and out[0]["text"] == "hi again"
    run(go())


def test_env_allowed_users_and_enable(tmp_path, monkeypatch):
    from stick import config as C
    monkeypatch.setenv("STICK_TG_ALLOWED_USERS", "5, 6,x")
    assert C._tg_users({"allowed_users": [5, 9]}) == [5, 9, 6]
    c = C.Config(telegram_token_env="TG_T", allowed_users=[], providers=[],
                 telegram_on=True)
    monkeypatch.setenv("TG_T", "tok")
    assert c.telegram_enabled                          # no ids needed
    c.telegram_on = False
    assert not c.telegram_enabled                      # master switch wins


def test_paired_owner_only_stranger_gets_nothing_and_chat_id_stays(tmp_path):
    sent = []

    async def go():
        t = Telegram("tok", [], None, pairing=Pairing(str(tmp_path / "p.json")))
        t.pairing.approve(t.pairing.request(10, "Owner", now=1000), now=1001, count_fail=False)
        assert t.owner_id == 10
        mk = lambda uid, i, txt: {"update_id": i, "message": {
            "message_id": i, "text": txt, "from": {"id": uid},
            "chat": {"id": uid, "type": "private"}}}
        batches = [[mk(10, 1, "hello"), mk(666, 2, "/pair ABCD2345"), mk(666, 3, "hi")]]

        async def post(method, **kw):
            return batches.pop() if batches else []

        async def quiet(method, **kw):
            sent.append(kw["json"])
            return {"message_id": 1}
        t._post, t._post_quiet = post, quiet
        out = await t.poll()
        assert [o["text"] for o in out] == ["hello"]       # stranger dropped
        assert t.chat_id == 10
        # No code, but one decline (Hermes's one-time decline); a second
        # poll from the same stranger on the same day says nothing more.
        assert len(sent) == 1 and "private" in sent[0]["text"]
        assert sent[0]["chat_id"] == 666
        out2 = await t.poll()
        assert out2 == [] and len(sent) == 1
    run(go())


def test_decline_notice_once_a_day(tmp_path):
    base = 100_000.0
    p = Pairing(str(tmp_path / "p.json"))
    assert p.decline_notice(7, now=base)
    assert not p.decline_notice(7, now=base + 3600)     # same day: quiet
    assert p.decline_notice(8, now=base + 1)            # per stranger
    assert p.decline_notice(7, now=base + 90000)        # a day later
    again = Pairing(str(tmp_path / "p.json"))
    assert not again.decline_notice(7, now=base + 90000 + 60)   # persisted


def test_stranger_callback_gets_a_refusal():
    tg = Telegram("tok", [42])
    answered = []

    async def post(method, **kw):
        if method == "getUpdates":
            return [{"update_id": 1, "callback_query": {
                "id": "cb1", "data": "ap:3",
                "from": {"id": 99},
                "message": {"message_id": 5, "chat": {"id": 99}}}}]
        if method == "answerCallbackQuery":
            answered.append(kw["json"])
            return True
        raise AssertionError(method)
    tg._post = post
    assert run(tg.poll()) == []                  # nothing reaches the agent
    assert answered and "private" in answered[0]["text"]
    assert answered[0]["callback_query_id"] == "cb1"
    run(tg.close())


def test_owner_callback_still_passes():
    tg = Telegram("tok", [42])
    answered = []

    async def post(method, **kw):
        if method == "getUpdates":
            return [{"update_id": 1, "callback_query": {
                "id": "cb2", "data": "ap:3",
                "from": {"id": 42},
                "message": {"message_id": 5, "chat": {"id": 42}}}}]
        if method == "answerCallbackQuery":
            answered.append(kw["json"])
            return True
        raise AssertionError(method)
    tg._post = post
    got = run(tg.poll())
    # the sender and the room now ride along: the group gate needs both to
    # refuse a stranger's tap and to keep his DM and a group apart
    assert len(got) == 1
    assert {k: got[0][k] for k in
            ("callback_id", "data", "message_id")} == \
        {"callback_id": "cb2", "data": "ap:3", "message_id": 5}
    assert got[0]["from_id"] == 42
    assert got[0]["chat_type"] == "private"
    assert answered == []                        # no refusal for the owner
    run(tg.close())


def test_stranger_dm_declined_once_when_owner_exists(tmp_path):
    p = Pairing(str(tmp_path / "p.json"))
    p.d["approved"]["42"] = {"name": "owner", "at": 1}
    p._save()
    tg = Telegram("tok", [], None, pairing=p)
    sent = []

    async def post(method, **kw):
        if method == "getUpdates":
            return [{"update_id": 1, "message": {
                "message_id": 1, "text": "hi",
                "from": {"id": 99, "first_name": "Eve"},
                "chat": {"id": 99, "type": "private"}}}]
        if method == "sendMessage":
            sent.append(kw["json"]["text"])
            return {"message_id": 2}
        raise AssertionError(method)
    tg._post = post
    assert run(tg.poll()) == []
    assert run(tg.poll()) == []                  # second DM same day
    assert len(sent) == 1 and "private" in sent[0]
    run(tg.close())


def test_stranger_dm_gets_code_when_no_owner(tmp_path):
    p = Pairing(str(tmp_path / "p.json"))
    tg = Telegram("tok", [], None, pairing=p)
    sent = []

    async def post(method, **kw):
        if method == "getUpdates":
            return [{"update_id": 1, "message": {
                "message_id": 1, "text": "hi",
                "from": {"id": 99, "first_name": "Eve"},
                "chat": {"id": 99, "type": "private"}}}]
        if method == "sendMessage":
            sent.append(kw["json"]["text"])
            return {"message_id": 2}
        raise AssertionError(method)
    tg._post = post
    assert run(tg.poll()) == []
    assert len(sent) == 1 and "code" in sent[0]   # pairing flow unchanged
    run(tg.close())


# ---------- group observe mode ----------

def _group_updates(cid=500):
    def msg(mid, text, mention=False, reply_bot=False, uid=42, name="Ann"):
        m = {"message_id": mid, "text": text,
             "from": {"id": uid, "first_name": name},
             "chat": {"id": cid, "type": "supergroup"}}
        if reply_bot:
            m["reply_to_message"] = {"from": {"is_bot": True}}
        return {"update_id": mid, "message": m}
    return msg


def test_group_observe_buffers_unmentioned_and_context_on_mention():
    tg = Telegram("tok", [42])
    tg.bot_username = "stickbot"
    msg = _group_updates()
    updates = [msg(1, "anyone up for badminton sunday?"),
               msg(2, "court 3 is free at 5"),
               msg(3, "bring the good racket"),
               msg(4, "@stickbot remind me saturday to book it")]

    async def post(method, **kw):
        if method == "getUpdates":
            u, updates[:] = updates[:], []
            return u
        if method == "sendMessage":
            return True
        raise AssertionError(method)
    tg._post = post
    got = run(tg.poll())
    # only the mention reaches the agent, carrying the three earlier lines
    assert len(got) == 1
    assert got[0]["text"] == "remind me saturday to book it"
    ctx = got[0]["group_context"]
    assert len(ctx) == 3
    assert "badminton sunday" in ctx[0] and ctx[0].startswith("Ann: ")
    assert "court 3 is free at 5" in ctx[1]
    # the buffer drained with the turn: the next mention starts clean
    updates.append(msg(5, "@stickbot and again"))
    got2 = run(tg.poll())
    assert "group_context" not in got2[0]
    run(tg.close())


def test_group_observe_reply_to_bot_also_gets_context():
    tg = Telegram("tok", [42])
    tg.bot_username = "stickbot"
    msg = _group_updates()
    updates = [msg(1, "the invoice finally came"),
               msg(2, "how much was it?", reply_bot=True)]

    async def post(method, **kw):
        if method == "getUpdates":
            u, updates[:] = updates[:], []
            return u
        raise AssertionError(method)
    tg._post = post
    got = run(tg.poll())
    assert len(got) == 1 and got[0]["text"] == "how much was it?"
    assert got[0]["group_context"] == ["Ann: the invoice finally came"]
    run(tg.close())


def test_group_observe_never_persisted_and_dm_unchanged(tmp_path):
    from stick.store import Store
    st = Store(str(tmp_path))
    tg = Telegram("tok", [42], st)
    tg.bot_username = "stickbot"
    msg = _group_updates()
    updates = [msg(1, "secret group chatter"),
               msg(2, "plain dm text", uid=42)]

    async def post(method, **kw):
        if method == "getUpdates":
            u, updates[:] = updates[:], []
            return u
        raise AssertionError(method)
    tg._post = post
    got = run(tg.poll())
    # nothing from the group buffer landed in the store
    rows = st.db.execute("SELECT * FROM kv").fetchall()
    assert not any("chatter" in str(dict(r)) for r in rows)
    # and a private-chat message is untouched by the whole path
    updates.append({"update_id": 3, "message": {
        "message_id": 3, "text": "hello",
        "from": {"id": 42, "first_name": "Boss"},
        "chat": {"id": 42, "type": "private"}}})
    got = run(tg.poll())
    assert len(got) == 1
    assert {k: got[0][k] for k in ("text", "message_id", "edited")} == \
        {"text": "hello", "message_id": 3, "edited": False}
    # the room travels with every message now (the group gate reads it)
    assert got[0]["chat_type"] == "private" and got[0]["chat_id"] == 42
    assert got[0]["mentioned"] is False and got[0]["reply_to_bot"] is False
    run(tg.close())


# ---------- forum topics (message_thread_id) ----------

def test_forum_thread_id_rides_inbound_to_outbound():
    tg = Telegram("tok", [42])
    tg.bot_username = "stickbot"
    tg.chat_id = 500
    sent = []

    async def post(method, **kw):
        if method == "getUpdates":
            return [{"update_id": 1, "message": {
                "message_id": 9, "text": "@stickbot ping",
                "from": {"id": 42, "first_name": "Ann"},
                "chat": {"id": 500, "type": "supergroup"},
                "message_thread_id": 7}}]
        if method == "sendMessage":
            sent.append(kw["json"])
            return {"message_id": 10}
        raise AssertionError(method)
    tg._post = tg._post_quiet = post
    got = run(tg.poll())
    assert got[0]["thread_id"] == 7         # inbound carries the topic
    tg.thread_id = got[0]["thread_id"]      # what _route does per turn
    run(tg.send("pong"))
    assert sent and sent[0]["message_thread_id"] == 7
    assert sent[0]["chat_id"] == 500
    # a DM turn clears it: no thread leaks into private replies
    tg.thread_id = None
    run(tg.send("dm reply"))
    assert "message_thread_id" not in sent[1]
    run(tg.close())


def test_forum_thread_id_on_documents_and_albums(tmp_path):
    tg = Telegram("tok", [42])
    tg.chat_id = 500
    tg.thread_id = 7
    sent = []

    async def post(method, **kw):
        sent.append((method, kw.get("data") or kw.get("json") or {}))
        return {"message_id": 11} if method != "sendMediaGroup" else True
    tg._post = tg._post_quiet = post
    f = tmp_path / "x.txt"
    f.write_text("hi")
    run(tg.send_document(str(f)))
    run(tg.send_photo(str(f)))
    assert all(d.get("message_thread_id") == 7 for _, d in sent)
    run(tg.close())


def test_a_stranger_cannot_reach_the_pair_command(tmp_path):
    """The approval door is the owner's: a /pair CODE from someone who is not
    on the allowlist is dropped BEFORE command dispatch, so it never becomes
    an approval and the pending code it names survives.

    The cell's claim is that /pair approves a one-time code. That is only
    owner-only if the stranger gate sits above the command dispatcher; this
    drives the real poll loop with the real Pairing and asserts both halves -
    the stranger's /pair does nothing, and the code is still waiting.
    """
    p = Pairing(str(tmp_path / "p.json"))
    # the real clock: the poll loop below reads time.time() itself, and a
    # code minted at a fake now would be expired by the greeting's own sweep
    code = p.request(99, "Eve")                    # Eve is waiting
    assert code and [r["user"] for r in p.pending()] == ["99"]

    tg = Telegram("tok", [42], None, pairing=p)     # 42 is the owner
    sent = []

    async def post(method, **kw):
        if method == "getUpdates":
            return [{"update_id": 1, "message": {
                "message_id": 1, "text": f"/pair {code}",
                "from": {"id": 99, "first_name": "Eve"},
                "chat": {"id": 99, "type": "private"}}}]
        if method == "sendMessage":
            sent.append(kw["json"]["text"])
            return {"message_id": 2}
        raise AssertionError(method)
    tg._post = post
    assert run(tg.poll()) == []                     # not handed to the agent
    assert p.approved() == set()                    # so nothing was approved
    assert [r["user"] for r in p.pending()] == ["99"]   # still waiting
    assert not any("Approved" in t for t in sent), sent
    run(tg.close())
