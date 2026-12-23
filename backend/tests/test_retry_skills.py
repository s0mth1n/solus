"""/retry and /skills from chat.

/retry is a port of hermes-agent's command (gateway/slash_commands_session.py
_handle_retry_command, with the rules in session_rules/turns.py
retryable_user_text). What we took is their refusal logic: only plain text may
be replayed, so an image, a voice note, a file or an empty turn is refused
before anything is touched. What we changed: their handler rewinds the
transcript and re-sends; we do not delete his rows, the retried text goes in as
a new turn through the normal path. Their rewind-replay-across-a-lost-ack
machinery is transport for their admission ledger and is left behind.

/skills lists what I know how to do, from the same curator listing the
skills_admin tool uses, so chat and tool cannot disagree.
"""
import asyncio
import json
import time as _t

from stick import agent as ag
from test_core import make_app, run


def _texts(app):
    return " ".join(t for k, t in app.tg.sent if k == "text")


def test_retry_resends_the_last_ask_as_a_turn(tmp_path):
    """A dropped turn comes back as a real turn carrying his own words.

    THE PLAIN WORD IS NARROWER THAN THE COMMAND WAS (F, 12-21). Plain "retry"
    re-sends a turn that was DROPPED - agent._RETRY_PLAIN over the
    dropped_turn record - and answers "Nothing dropped to retry." when there
    is none, where /retry re-sent his last ask whether or not anything had
    been lost. The wider promise is issue #476 ("run the last ask again"),
    and it is not invented here: re-sending an ask can be an expensive model
    call, which is a behaviour decision rather than a test migration. So the
    dropped work is seeded the way the product records it, and what is
    asserted is what this path promises.
    """
    app, srv = make_app(tmp_path, {"front": [{"content": "first answer"},
                                             {"content": "second answer"}]})
    ask = "what should I pack for a week in Goa in January?"
    app.store.kv_set("dropped_turn", json.dumps({"text": ask,
                                                 "message_id": 1}))

    async def go():
        await app.handle({"text": "retry", "message_id": 2})
        for _ in range(300):
            if any(ask in json.dumps(b) for b in srv.requests):
                break
            await asyncio.sleep(0.05)
    run(asyncio.wait_for(go(), timeout=60))
    assert any(ask in json.dumps(b) for b in srv.requests), srv.requests
    assert "Retrying: " + ask in _texts(app), _texts(app)
    assert "Nothing dropped to retry." not in _texts(app), _texts(app)
    assert app.store.kv_get("dropped_turn", "") == "", (
        "the dropped turn was not cleared, so a second retry would run it "
        "again")
    srv.stop()


def test_retry_refuses_a_media_turn_and_touches_nothing(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "an answer"}]})
    app.store.add_message(ag.CHAT_SESSION, "user", "[photo/voice/file]")
    app.store.add_message(ag.CHAT_SESSION, "assistant", "a picture")

    async def go():
        await app._command("/retry", {"message_id": 2})
    run(asyncio.wait_for(go(), timeout=60))
    said = _texts(app)
    assert "can't re-send" in said and "image" in said, said
    assert not any("photo/voice/file" in str(b) for b in srv.requests), \
        srv.requests
    srv.stop()


def test_retry_with_no_previous_message_says_so(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})

    async def go():
        await app._command("/retry", {"message_id": 1})
    run(asyncio.wait_for(go(), timeout=60))
    assert "nothing before it" in _texts(app), _texts(app)
    srv.stop()


def test_retry_reruns_an_outstanding_offer_instead_of_resending(tmp_path):
    app, srv = make_app(tmp_path, {"worker": [{"content": "done"}],
                                   "front": [{"content": "ok"}]})
    tid = app.store.task_create("find a walnut dining set", "under 40k")
    app.store.db.execute("UPDATE tasks SET status='interrupted' WHERE id=?",
                         (tid,))
    app.store.db.commit()
    app.store.kv_set("rerun_offer", f"[{tid}]")
    app.store.kv_set("rerun_offer_ts", str(_t.time()))

    async def go():
        await app._command("/retry", {"message_id": 1})
        for _ in range(300):
            if app.store.kv_get("rerun_offer", "[]") == "[]":
                break
            await asyncio.sleep(0.02)
    run(asyncio.wait_for(go(), timeout=60))
    assert app.store.kv_get("rerun_offer", "[]") == "[]"
    assert "walnut dining set" in _texts(app), _texts(app)
    srv.stop()


def test_skills_lists_what_i_know_how_to_do(tmp_path):
    """/skills is the listing he can act on: a learned skill by name with its
    one-line description, from the same curator listing the skills_admin tool
    uses, so chat and tool cannot disagree."""
    import os

    from stick import curator
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    root = curator.approved_dir(app.cfg.data_dir)
    os.makedirs(root, exist_ok=True)
    with open(os.path.join(root, "table-booking.md"), "w") as f:
        f.write("---\nname: table-booking\n"
                "description: book a table and confirm it\n---\nsteps\n")

    async def go():
        # the handler directly: the plain words for skills go through
        # his_things(kind="skills") and the model, which is
        # test_his_things_from_plain_words.py's job, not this file's
        await app._command("/skills", {"message_id": 1})
    run(asyncio.wait_for(go(), timeout=60))
    said = _texts(app)
    srv.stop()
    assert "table-booking" in said and "book a table and confirm it" in said, \
        said
    assert len(said) < 2000, said


