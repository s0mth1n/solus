"""Restart boundary: recovered pre-boot messages get their own unit,
approval card ids survive restarts, orphaned cards close at boot."""
import json
import os
import time
from test_core import make_app, run

HERE = os.path.dirname(os.path.abspath(__file__))


def test_recovered_pending_text_gets_own_unit(tmp_path):
    script = {"front": [{"content": "on it"}] * 4}
    app, srv = make_app(tmp_path, script)
    app.cfg.burst_debounce = 0.15
    app.cfg.chain_hold = 0.4
    app.cfg.chain_max_hold = 30
    app._pending("add", 99, "remind me tomorrow evening")
    run(app._boot_recovery())

    async def go():
        import asyncio
        await app.handle({"text": "quick thing for the pune trip",
                          "message_id": 1})
        await app.handle({"text": "remind me tomorrow evening",
                          "message_id": 2})
        await asyncio.sleep(1.0)
    run(go())
    users = []
    for r in srv.requests:
        for m in r.get("messages", []):
            if m.get("role") == "user" and ("pune" in str(m.get("content"))
                                            or "remind me" in
                                            str(m.get("content"))):
                users.append(str(m["content"]))
    # two separate turns, never one stitched blob
    assert any("pune" in u and "remind me" not in u for u in users), users
    assert any("remind me" in u for u in users)
    stale = [u for u in users if "remind me" in u]
    assert "[from before the restart]" in stale[0]
    srv.stop()


def test_pre_restart_claim_once_and_expiry(tmp_path):
    app, srv = make_app(tmp_path, [])
    app.store.kv_set("boot_pending_texts", json.dumps(
        {"ts": time.time(), "texts": ["gate code 4417"]}))
    assert app._pre_restart_claim("gate code 4417")
    assert not app._pre_restart_claim("gate code 4417")   # once only
    assert not app._pre_restart_claim("something else")
    app.store.kv_set("boot_pending_texts", json.dumps(
        {"ts": time.time() - 3600, "texts": ["old"]}))
    assert not app._pre_restart_claim("old")              # window closed
    srv.stop()


def test_approval_ids_survive_restart(tmp_path):
    app, srv = make_app(tmp_path, [])
    app.store.kv_set("req_seq", "41")         # last boot handed out 41
    assert app._new_request_id() == app._REQ_BASE + 42
    assert app.store.kv_get("req_seq") == "42"
    # a fresh process on the same data dir continues, never restarts
    assert not hasattr(app, "_req_seq2")
    delattr(app, "_req_seq")
    assert app._new_request_id() == app._REQ_BASE + 43
    srv.stop()


def test_boot_closes_orphaned_approval_cards(tmp_path):
    from stick import appapi
    app, srv = make_app(tmp_path, [])
    api = appapi.register(app)
    api.emit("approval", approval={"id": "ap-1000000007", "summary": "old"})
    api.emit("approval", approval={"id": "ap-1000000008", "summary": "done"})
    api.emit("approval_resolved",
             approval={"id": "ap-1000000008", "status": "approved"})
    run(app._boot_recovery())
    rows = [json.loads(r[1]) for r in app.store.db.execute(
        "SELECT type, payload FROM app_outbox WHERE type="
        "'approval_resolved'")]
    statuses = {r["approval"]["id"]: r["approval"]["status"] for r in rows}
    # the orphaned card closes as interrupted, the resolved one untouched
    assert statuses["ap-1000000007"] == "interrupted"
    assert statuses["ap-1000000008"] == "approved"
    srv.stop()


def test_the_boot_says_what_it_is_doing_before_it_does_it():
    """A boot that wrote nothing for three minutes could not be told apart
    from a hang. Every step announces itself before the work, and the poll is
    announced before the channel's optional setup."""
    src = open(os.path.join(HERE, "..", "stick", "__main__.py")).read()
    boot = [ln for ln in src.splitlines() if '"[boot]' in ln]
    assert len(boot) >= 4, boot
    body = src.split("async def amain", 1)[1]
    assert body.index('"[boot] starting"') < body.index("config_mod.load")
    assert body.index('"[boot] starting the long poll"') < body.index(
        "tg.setup()")
    # and setup cannot hold the poll: it is bounded
    assert "asyncio.wait_for(tg.setup()" in body
