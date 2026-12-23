"""A message the app was told 202 for survives a kill before its turn."""
import asyncio
import json

from stick.store import Store
from test_appapi import make, req, run


def test_accepted_message_is_pending_before_the_ack(tmp_path):
    async def go():
        api, got = make(tmp_path, on_message=lambda item: None)
        await api.start()
        s, r = await req(api, "POST", "/v1/message", {"text": "book the 7am train"})
        assert s == 202
        # simulate the kill right here: a brand-new process reads the db
        st2 = Store(str(tmp_path))
        pend = json.loads(st2.kv_get("pending_msgs", "{}"))
        assert list(pend.values()) == ["book the 7am train"]
        await api.stop()
    run(go())


def test_slash_commands_and_bad_input_are_not_pending(tmp_path):
    async def go():
        api, _ = make(tmp_path, on_message=lambda item: None)
        await api.start()
        # a slash word is read as the words after it (F, 12-21): "status"
        # reaches the same local readout, so nothing is left pending. The
        # slash form is kept because this test's subject is the transport's
        # pending map, not the word.
        assert (await req(api, "POST", "/v1/message", {"text": "/status"}))[0] == 202
        assert (await req(api, "POST", "/v1/message", {"text": ""}))[0] == 400
        assert (await req(api, "POST", "/v1/message", {"text": "x" * 100001}))[0] == 400
        await api.stop()
        pend = json.loads(Store(str(tmp_path)).kv_get("pending_msgs", "{}"))
        assert pend == {}
    run(go())


def test_long_unicode_text_is_cut_and_many_messages_all_kept(tmp_path):
    async def go():
        api, _ = make(tmp_path, on_message=lambda item: None)
        await api.start()
        await req(api, "POST", "/v1/message", {"text": "é" * 5000})
        for i in range(30):
            await req(api, "POST", "/v1/message", {"text": f"m{i}"})
            await asyncio.sleep(0.002)
        await api.stop()
        pend = json.loads(Store(str(tmp_path)).kv_get("pending_msgs", "{}"))
        assert len(pend) == 31
        assert max(len(v) for v in pend.values()) == 300
    run(go())


def test_boot_announces_the_dropped_message_and_offers_it(tmp_path):
    from test_core import make_app
    app, srv = make_app(tmp_path, [])
    app.store.kv_set("pending_msgs", json.dumps({"-1": "book the 7am train"}))
    run(app._boot_recovery())
    said = [b for k, b in app.tg.sent if k == "text"]
    assert any("book the 7am train" in t for t in said)
    assert json.loads(app.store.kv_get("pending_msgs", "{}")) == {}
    assert json.loads(app.store.kv_get("text_offer"))["text"] == "book the 7am train"
    # a second boot says nothing more
    n = len(app.tg.sent)
    run(app._boot_recovery())
    assert len(app.tg.sent) == n
    srv.stop()


def test_corrupt_pending_value_does_not_crash_boot(tmp_path):
    from test_core import make_app
    app, srv = make_app(tmp_path, [])
    app.store.kv_set("pending_msgs", "{not json")
    run(app._boot_recovery())
    srv.stop()
    # THE VALUE IS THE POINT (#167): a boot that leaves "{not json" in place
    # re-parses it on every start and passes a test that only calls boot.
    got = app.store.kv_get("pending_msgs", "")
    assert "{not json" not in (got or ""), got
    if got:
        json.loads(got)


from test_core import make_app  # noqa: E402


def test_done_but_undelivered_is_redelivered_once_on_boot(tmp_path):
    """Durable result delivery: a task that finished but crashed before
    the send is re-delivered once through the normal path."""
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("t", "b", origin_msg=1)
    app.store.task_finish(tid, "done", "the answer is 4", [])

    async def go():
        delivery = asyncio.create_task(app._delivery_loop())
        try:
            await app._boot_recovery()
            for _ in range(200):
                if any(k == "text" and "answer is 4" in b
                       for k, b in app.tg.sent):
                    break
                await asyncio.sleep(0.05)
            else:
                raise AssertionError(f"no redelivery: {app.tg.sent}")
        finally:
            delivery.cancel()
    run(go())
    assert app.store.task_get(tid)["delivered"] == 1
    # a second boot sweep does not send it again
    n = len(app.tg.sent)
    run(app._boot_recovery())
    run(asyncio.sleep(0.2))
    assert len(app.tg.sent) == n
    srv.stop()


def test_normal_delivery_marks_delivered_no_duplicate(tmp_path):
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("t", "b", origin_msg=1)
    app.store.task_finish(tid, "done", "done text", [])
    run(app._deliver_inner({"task_id": tid, "ok": True, "text": "done text",
                            "files": [], "caveat": "", "verbatim": False}))
    assert app.store.task_get(tid)["delivered"] == 1
    assert app.store.tasks_undelivered(__import__("time").time()) == []
    srv.stop()
