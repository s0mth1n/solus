"""A send the app took is a send, at every call site that asks.

NullTG is app-only: no chat, the app mirror is the front door, and send answers
0 because there is no message id to give. `_say` returns that 0, and a caller
that reads the return as "did it go" concluded nothing happened - so on an
app-only host a reminder ack was discarded as unsent, an approved schedule's ack
was never recorded, a boot notice was retried five times with backoff and then
its offers were dropped, a brief never spent the day, a restart notice was said
again on the next boot, a question that landed was traced as lost, and a failed
delivery left its task open.

`_went_ok` is the caller-side question. `_say`'s return is unchanged, on
purpose: it is an id first, and a truthy marker for a send with no id is how a
made-up id reaches a record.
"""
import asyncio
import json

from test_core import make_app, run
from solus import agent as AG
from solus.telegram import NullTG


class CountingNull(NullTG):
    """App-only, and it counts how many times a line was handed to it."""

    def __init__(self):
        super().__init__()
        self.sends = 0

    async def send(self, text, reply_to=None, buttons=None):
        self.sends += 1
        return await super().send(text, reply_to=reply_to, buttons=buttons)


def _traced(app):
    seen = []
    orig = app.trace
    app.trace = lambda e, **f: (seen.append(e), orig(e, **f))
    return seen


def _app(tmp_path, script=None):
    return make_app(tmp_path, script if script is not None else
                    {"front": [], "worker": []})


def test_a_boot_notice_the_app_took_is_not_retried(tmp_path, monkeypatch):
    """Every app-only boot used to pay five attempts with backoff (up to ~31s)
    and then record the notice as undelivered, dropping the rerun offer."""
    app, srv = _app(tmp_path)
    app.tg = tg = CountingNull()
    app._boot_retry = 0
    monkeypatch.setattr(
        app.store, "tasks_lost_at_boot",
        lambda: [{"id": 4, "title": "the report", "brief": "make the report"}])
    try:
        run(asyncio.wait_for(app._boot_recovery(), 30))
        assert tg.sends == 1, tg.sends
        assert json.loads(app.store.kv_get("rerun_offer") or "[]") == [4]
        assert app.store.kv_get("rerun_offer_ts", "")
    finally:
        srv.stop()


def test_a_reminder_ack_the_app_took_stays_in_the_set(tmp_path):
    app, srv = _app(tmp_path)
    app.tg = NullTG()
    app._current_msg_id = 7
    seen = _traced(app)
    try:
        run(app._reminder_backstop(
            "remind me at 8:15 pm to call the bank", ""))
        assert 7 in (getattr(app, "_reminder_ack_mids", None) or set()), (
            getattr(app, "_reminder_ack_mids", None))
        assert "reminder_ack_sent_alone" in seen, seen[-8:]
        assert "reminder_ack_not_sent" not in seen, seen[-8:]
    finally:
        srv.stop()


def test_an_approved_schedule_ack_the_app_took_is_recorded(tmp_path,
                                                           monkeypatch):
    app, srv = _app(tmp_path)
    app.tg = NullTG()
    app._current_msg_id = 11

    async def grant(*a, **k):
        return True

    monkeypatch.setattr(app, "_ask_request", grant)
    token = AG._TURN_TEXT.set("remind me every day at 8am to call the bank")
    try:
        out = run(app.schedule_gated("daily at 8am", "call the bank", None))
        assert out.startswith("scheduled"), out
        assert 11 in (getattr(app, "_approval_acked_mids", None) or set()), (
            getattr(app, "_approval_acked_mids", None))
    finally:
        AG._TURN_TEXT.reset(token)
        srv.stop()


def test_a_failed_delivery_on_app_only_closes_the_task(tmp_path):
    app, srv = _app(tmp_path)
    app.tg = NullTG()
    tid = app.store.task_create("report", "make me a report", origin_msg=3)
    try:
        run(app._deliver({"task_id": tid, "ok": False, "text": "",
                          "files": []}))
        assert app.store.task_get(tid)["delivered"], (
            "the app took the line and the task was left open")
    finally:
        srv.stop()


def test_a_brief_the_app_took_spends_the_day(tmp_path, monkeypatch):
    from solus import brief as _brief
    app, srv = _app(tmp_path, {})
    app.tg = NullTG()
    monkeypatch.setattr(_brief, "build", lambda _app, _now=None: "the brief")
    seen = _traced(app)
    try:
        out = run(asyncio.wait_for(app._send_brief(), 30))
        assert out is True, out
        assert app.store.kv_get("brief_last", "") != ""
        assert "brief_sent" in seen, seen[-8:]
        assert "brief_not_sent" not in seen, seen[-8:]
    finally:
        srv.stop()


def test_a_restart_line_the_app_took_is_not_said_again(tmp_path):
    app, srv = _app(tmp_path)
    app.tg = NullTG()
    try:
        run(app._say_why_it_restarted("killed", 0))
        assert app.store.kv_get("restart_said_ts", ""), (
            "the restart line was said and the record says it was not")
    finally:
        srv.stop()


def test_a_question_the_app_took_is_traced_as_delivered(tmp_path):
    app, srv = _app(tmp_path)
    app.tg = NullTG()
    seen = _traced(app)
    app._asked_this_turn = "code_composed"
    try:
        run(app._send_and_record("Which folder?", 5))
        assert "ask_delivered" in seen, seen[-8:]
        assert "ask_lost" not in seen, seen[-8:]
    finally:
        srv.stop()


def test_a_secret_link_the_app_took_is_traced_as_sent(tmp_path):
    from solus import consent
    app, srv = _app(tmp_path)
    app.tg = NullTG()
    app.cfg.public_base_url = "https://solus.test"
    consent.configure(app.cfg.data_dir, "https://solus.test", 900)
    seen = _traced(app)
    try:
        link = run(asyncio.wait_for(
            app.request_secret_link("SHOP_PW", ["shop.example"], "to buy"), 30))
        assert "https://solus.test/s/" in link, link
        assert "secret_link_sent" in seen, seen[-8:]
        assert "secret_link_not_sent" not in seen, seen[-8:]
    finally:
        srv.stop()


def test_an_app_only_approval_card_records_no_id(tmp_path):
    app, srv = _app(tmp_path)
    app.tg = NullTG()
    outcome = {}

    async def go():
        task = asyncio.ensure_future(
            app._ask_approval(1, "rm -rf ./old", "", tier="high",
                              outcome=outcome))
        for _ in range(100):
            pend = outcome.get("pend")
            if pend is not None:
                break
            await asyncio.sleep(0.05)
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass
        return outcome.get("pend")

    try:
        pend = run(go())
        assert pend is not None, outcome
        assert pend["mid"] is None, (
            "the card recorded an id this transport never gave: %r"
            % (pend["mid"],))
    finally:
        srv.stop()
