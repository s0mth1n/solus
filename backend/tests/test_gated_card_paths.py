"""One rule, six doors: a gated card is cleared by the page and nothing else.

Row 56 put a second factor in front of a delete that cannot be undone, and the
rule lived in the two places I happened to write it. An independent run found a
third door that knew nothing about it. There are six sites that can grant a
card - the Telegram tap, /approve typed as a command, the app API over a live
card, the app API over a parked row, the typed yes in the chat, and the waiter
that grants whatever the row says - and every one of them now asks
`_may_grant`.

These tests are per door on purpose: a test that passes while its door is
bypassed is the defect this file exists to prevent, so each one drives its own
door and the mutation run removes each call in turn.
"""
import asyncio
import json
import time

import pytest

from stick import consent, secondfactor as sf
from stick.store import Store

from test_core import make_app


def run(coro):
    return asyncio.run(coro)


def _gated_app(tmp_path, monkeypatch):
    """An app with an enrolled authenticator and one gated card waiting."""
    app, srv = make_app(tmp_path, [])
    monkeypatch.setattr(sf, "_PATH",
                        [str(app.cfg.data_dir) + "/second_factor.seed"])
    sf.enrol()
    # a gated card needs the page that asks for the code, or _factor_for
    # refuses before the card (a box with no public_base_url)
    consent.configure(str(app.cfg.data_dir), "https://stick.test", 900)
    return app, srv


def _pend(app, tid=1, gate="", page_ok=False):
    pend = {"event": asyncio.Event(), "granted": False,
            "needs_factor": True, "action_key": "", "gate": gate,
            "card": {"id": f"ap-{tid}", "needs_factor": True, "gate": gate},
            "answered": False, "expires": time.time() + 600}
    if page_ok:
        pend["page_ok"] = True
    app.pending_approvals[tid] = pend
    return pend


def _said(app):
    return [b for k, b in app.tg.sent if k in ("text", "cb")]


# ---------- door 1: the Telegram tap ----------

def test_the_tap_cannot_clear_a_gated_card(tmp_path, monkeypatch):
    """The button is in the conversation that asked for the command, which is
    exactly what the factor exists to stop being enough."""
    app, srv = _gated_app(tmp_path, monkeypatch)
    try:
        pend = _pend(app, 1)
        run(app._callback({"data": "ap:1", "callback_id": "cb1",
                           "message_id": 7}))
        assert pend["granted"] is False
        assert pend.get("answered") is not True
        assert any("not enough" in s for s in _said(app))
        assert any("Needs your code" in s for s in _said(app))
    finally:
        srv.stop()


# ---------- door 2: /approve typed as a command ----------

def test_the_approve_command_cannot_clear_a_gated_card(tmp_path, monkeypatch):
    app, srv = _gated_app(tmp_path, monkeypatch)
    try:
        pend = _pend(app, 1)
        run(app._approval_cmd("/approve 1", {"message_id": 8}, True))
        assert pend["granted"] is False
        assert any("not enough" in s for s in _said(app))
    finally:
        srv.stop()


# ---------- door 3: the app API over a live card ----------

def test_the_app_api_cannot_clear_a_gated_card(tmp_path, monkeypatch):
    app, srv = _gated_app(tmp_path, monkeypatch)
    try:
        pend = _pend(app, 1)
        out = app._app_approval("ap-1", True)
        assert isinstance(out, dict) and out.get("needs_factor") is True
        assert out.get("why")
        assert pend["granted"] is False
        assert app.store.approval_get("ap-1") is None or \
            app.store.approval_get("ap-1")["status"] == "pending"
    finally:
        srv.stop()


# ---------- door 4: the app API over a parked row ----------

def test_the_app_api_cannot_clear_a_parked_gated_card(tmp_path, monkeypatch):
    """The answer can arrive in another process, which sees only the row. The
    rule therefore has to be on the row."""
    app, srv = _gated_app(tmp_path, monkeypatch)
    try:
        app.store.approval_open("ap-9", 1, {
            "id": "ap-9", "text": "rm -rf notes", "action_key": "",
            "needs_factor": True, "gate": "cg-x"})
        out = app._app_approval("ap-9", True)
        assert isinstance(out, dict) and out.get("needs_factor") is True
        assert app.store.approval_get("ap-9")["status"] == "pending"
    finally:
        srv.stop()


# ---------- door 5: the typed yes in the chat ----------

def test_the_typed_yes_cannot_clear_a_gated_card(tmp_path, monkeypatch):
    app, srv = _gated_app(tmp_path, monkeypatch)
    try:
        pend = _pend(app, 1)
        run(app._resolve_card(1, True, 9, via="typed"))
        assert pend["granted"] is False
        assert any("not enough" in s for s in _said(app))
    finally:
        srv.stop()


# ---------- door 6: the waiter that grants what the row says ----------

def test_the_waiter_does_not_grant_a_gated_row_that_skipped_the_page(
        tmp_path, monkeypatch):
    app, srv = _gated_app(tmp_path, monkeypatch)
    try:
        pend = _pend(app, 1)
        app.store.approval_open("ap-1", 1, {
            "id": "ap-1", "text": "rm -rf notes", "action_key": "",
            "needs_factor": True, "gate": ""})
        # a row that says approved, written by something that never asked
        app.store.approval_answer("ap-1", True, "once")
        ev = asyncio.Event()
        try:
            run(asyncio.wait_for(app._await_approval("ap-1", ev), timeout=1.0))
        except asyncio.TimeoutError:
            pass
        assert pend["granted"] is False
        assert pend.get("reason")
    finally:
        srv.stop()


# ---------- door 7: a second ask riding a card already on screen ----------

def test_a_gated_ask_does_not_ride_a_card_that_never_asked_for_a_code(
        tmp_path, monkeypatch):
    """The same command is not the same question. A gated ask that rode a
    plain card would inherit a grant nobody proved."""
    app, srv = _gated_app(tmp_path, monkeypatch)
    cmd = "rm -rf /home/sandbox/data/notes"
    try:
        plain = {"event": asyncio.Event(), "granted": True,
                 "needs_factor": False, "action_key": "", "gate": "",
                 "kind": "command", "command": cmd,
                 "card": {"id": "ap-7"}, "answered": False,
                 "expires": time.time() + 600}
        app.pending_approvals[7] = plain
        plain["event"].set()

        async def go():
            task = asyncio.ensure_future(app._ask_approval(
                1, cmd, "", kind="command", needs_factor=True))
            await asyncio.sleep(0.4)
            fresh = [k for k, v in app.pending_approvals.items()
                     if k != 7 and v.get("needs_factor")]
            assert fresh, "the gated ask rode a plain card"
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        run(go())
    finally:
        srv.stop()


def test_a_second_ask_that_rides_a_gated_card_asks_the_rule_again(
        tmp_path, monkeypatch):
    """The seventh door decides nothing itself: it reads the card it rode,
    and that grant has to pass the same predicate."""
    app, srv = _gated_app(tmp_path, monkeypatch)
    cmd = "rm -rf /home/sandbox/data/notes"
    try:
        twin = {"event": asyncio.Event(), "granted": False,
                "needs_factor": True, "action_key": "", "gate": "cg-gone",
                "kind": "command", "command": cmd,
                "card": {"id": "ap-7"}, "answered": False,
                "expires": time.time() + 600}
        app.pending_approvals[7] = twin

        async def go():
            task = asyncio.ensure_future(app._ask_approval(
                1, cmd, "", kind="command", needs_factor=True))
            await asyncio.sleep(0.2)
            # the card it rode says granted, but no page cleared its gate
            twin["granted"] = True
            twin["event"].set()
            return await asyncio.wait_for(task, timeout=3)
        assert run(go()) is False
    finally:
        srv.stop()


# ---------- the page is the door that works ----------

def _page_gate(app, card="ap-1", needs_factor=True):
    consent.configure(str(app.cfg.data_dir), "https://stick.test", 900)
    # what AppAPI.__init__ installs in the process that serves the page
    consent.set_factor_verifier(lambda code: sf.verify(app.store, code))
    return consent.open_gate("approve", "rm -rf notes", card=card,
                             needs_factor=needs_factor)


def _code_now():
    return sf.code_at(sf._seed(), int(time.time() // sf.STEP))


def test_the_page_clears_it_and_the_waiter_honours_that(tmp_path, monkeypatch):
    app, srv = _gated_app(tmp_path, monkeypatch)
    try:
        gate = _page_gate(app)
        pend = _pend(app, 1, gate=gate["id"])
        r = consent.resolve(gate["token"], True, consent.Principal.link(),
                            code=_code_now())
        assert r["outcome"] == "approved", r
        out = app._app_approval("ap-1", True, via="page")
        assert out and not (isinstance(out, dict) and out.get("needs_factor"))
        assert pend["granted"] is True
    finally:
        srv.stop()


def test_a_claimed_page_answer_without_a_cleared_gate_is_refused(
        tmp_path, monkeypatch):
    """`via="page"` is a claim, not evidence. The gate is still open, so the
    answer is refused however it is labelled."""
    app, srv = _gated_app(tmp_path, monkeypatch)
    try:
        gate = _page_gate(app)
        pend = _pend(app, 1, gate=gate["id"])
        out = app._app_approval("ap-1", True, via="page")
        assert isinstance(out, dict) and out.get("needs_factor") is True
        assert pend["granted"] is False
        assert consent.get(gate["id"])["state"] == "open"
    finally:
        srv.stop()


def test_a_page_answer_reaches_the_waiter_in_another_process(
        tmp_path, monkeypatch):
    """The app serves the page and a worker child holds the card. The child's
    waiter never saw the page, so it used to refuse the one answer that is
    allowed. The gate is the durable record, and it is what the waiter asks."""
    app, srv = _gated_app(tmp_path, monkeypatch)
    try:
        gate = _page_gate(app)
        pend = _pend(app, 1, gate=gate["id"])
        app.store.approval_open("ap-1", 1, {
            "id": "ap-1", "text": "rm -rf notes", "action_key": "",
            "needs_factor": True, "gate": gate["id"]})
        r = consent.resolve(gate["token"], True, consent.Principal.link(),
                            code=_code_now())
        assert r["outcome"] == "approved", r
        # the other process wrote the row; this process never saw a flag
        assert app.store.approval_answer("ap-1", True, "once")
        ev = asyncio.Event()
        run(asyncio.wait_for(app._await_approval("ap-1", ev), timeout=2.0))
        assert pend["granted"] is True
    finally:
        srv.stop()


def test_a_wrong_code_through_the_gate_does_not_clear_it(tmp_path,
                                                         monkeypatch):
    """The code check lives where the gate is cleared, so a caller that
    forgets to ask first cannot approve without it."""
    app, srv = _gated_app(tmp_path, monkeypatch)
    try:
        gate = _page_gate(app)
        r = consent.resolve(gate["token"], True, consent.Principal.link(),
                            code="000000")
        assert r["outcome"] == "code_refused", r
        assert consent.get(gate["id"])["state"] == "open"
        # and a channel that is not the page cannot clear it at all
        r = consent.resolve(gate["token"], True,
                            consent.Principal.telegram_button("owner"))
        assert r["outcome"] == "needs_factor", r
        assert consent.get(gate["id"])["state"] == "open"
    finally:
        srv.stop()


# ---------- the enrolment link reaches the handler ----------

def test_the_enrolment_link_reaches_the_page(tmp_path, monkeypatch):
    """DRIVEN, NOT INFERRED. The router sent /f/ to the API routes, so the
    enrolment link answered 401 without the app token and 404 with it. This
    starts the server and asks it."""
    from stick.appapi import AppAPI
    store = Store(str(tmp_path / "data"))
    (tmp_path / "data").mkdir(exist_ok=True)
    monkeypatch.setattr(sf, "_PATH",
                        [str(tmp_path / "data" / "second_factor.seed")])
    consent.configure(str(tmp_path / "data"), "http://127.0.0.1:9")
    api = AppAPI(store, str(tmp_path / "data"), on_message=lambda i: None,
                 token="tok", port=0)
    gate = consent.open_gate("factor_enrol", "set up the authenticator",
                             risk="low")

    async def go():
        await api.start()
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1",
                                                           api.port)
            path = f"/f/{gate['token']}"
            writer.write(f"GET {path} HTTP/1.1\r\nHost: x\r\n"
                         "Connection: close\r\n\r\n".encode())
            await writer.drain()
            raw = await reader.read()
            writer.close()
            return raw
        finally:
            await api.stop()

    raw = run(go())
    head = raw.split(b"\r\n", 1)[0]
    assert b"200" in head, head
    assert b"otpauth://totp/" in raw, raw[:400]


# ---------- the same bytes, one tool to the left ----------

def test_a_destructive_snippet_cannot_be_cleared_by_a_tap(tmp_path,
                                                          monkeypatch):
    """execute_code is the same door, not a separate one.

    `rm -rf ~/notes` typed as a shell command demanded a code. The identical
    bytes inside execute_code(language="bash") raised a card that a tap
    cleared, on the same launcher and the same data dir. The snippet path now
    asks the same predicate, and this drives both halves: the card it raises
    needs the factor, and a tap on that card does not grant it.
    """
    from stick import tools
    app, srv = _gated_app(tmp_path, monkeypatch)
    try:
        cards = []

        async def fake_ask(*a, **k):
            cards.append(dict(k))
            app.pending_approvals[1] = {
                "event": asyncio.Event(), "granted": False,
                "needs_factor": bool(k.get("needs_factor")),
                "action_key": "", "gate": "", "card": {"id": "ap-1"},
                "answered": False, "expires": time.time() + 600}
            return False
        app._ask_approval = fake_ask
        ctx = tools.ToolContext(app.cfg, app.store)
        call = {"function": {"name": "execute_code", "arguments": json.dumps(
            {"language": "bash", "code": "rm -rf /home/sandbox/data/notes"})}}
        run(app._worker_tool_inner(call, ctx, 1))
        assert cards, "no card was raised for the snippet"
        assert cards[0].get("needs_factor") is True, cards[0]
        pend = app.pending_approvals[1]
        run(app._callback({"data": "ap:1", "callback_id": "cb1",
                           "message_id": 5}))
        assert pend["granted"] is False, "a tap cleared a destructive snippet"
        assert any("not enough" in s for s in _said(app))
    finally:
        srv.stop()


def test_a_snippet_with_nothing_enrolled_is_refused_not_carded(tmp_path,
                                                               monkeypatch):
    from stick import tools
    app, srv = make_app(tmp_path, [])
    monkeypatch.setattr(sf, "_PATH",
                        [str(app.cfg.data_dir) + "/second_factor.seed"])
    try:
        asked = []

        async def fake_ask(*a, **k):
            asked.append(k)
            return True
        app._ask_approval = fake_ask
        ctx = tools.ToolContext(app.cfg, app.store)
        call = {"function": {"name": "execute_code", "arguments": json.dumps(
            {"language": "bash", "code": "rm -rf /home/sandbox/data/notes"})}}
        out = run(app._worker_tool_inner(call, ctx, 1))
        assert out.startswith("denied"), out[:200]
        assert "authenticator" in out
        assert asked == [], "a card was offered with no factor enrolled"
    finally:
        srv.stop()


def test_a_broken_import_is_a_refusal_not_a_crash(tmp_path, monkeypatch):
    """The fallback is the part that matters, and this really breaks it.

    Poisoning sys.modules alone does NOT break `from . import secondfactor`:
    the module is already imported and the package attribute is what the
    import machinery finds first, so an earlier version of this test passed
    while the import worked perfectly - a check that could not fail. This
    poisons all three doors: the sys.modules entry, the package attribute and
    builtins.__import__ itself. Then it asserts the wording ONLY the failure
    branch produces, so the ordinary no-authenticator refusal cannot satisfy
    it.
    """
    import builtins
    import sys
    import stick
    from stick import tools
    app, srv = make_app(tmp_path, [])
    real_import = builtins.__import__
    had_attr = hasattr(stick, "secondfactor")
    saved_attr = getattr(stick, "secondfactor", None)
    saved_mod = sys.modules.get("stick.secondfactor")

    def blocked(name, *a, **k):
        if "secondfactor" in str(name):
            raise ImportError("no secondfactor for this test")
        return real_import(name, *a, **k)

    sys.modules["stick.secondfactor"] = None
    if had_attr:
        delattr(stick, "secondfactor")
    builtins.__import__ = blocked
    try:
        ctx = tools.ToolContext(app.cfg, app.store)
        call = {"function": {"name": "execute_code", "arguments": json.dumps(
            {"language": "bash", "code": "rm -rf /home/sandbox/data/notes"})}}
        out = run(app._worker_tool_inner(call, ctx, 1))
        assert "the check for the code could not run" in out, out[:300]
        out2 = run(app._front_tool_inner({"function": {
            "name": "shell", "arguments": json.dumps(
                {"command": "rm -rf /home/sandbox/data/notes"})}}))
        assert "the check for the code could not run" in out2, out2[:300]
    finally:
        builtins.__import__ = real_import
        if saved_mod is not None:
            sys.modules["stick.secondfactor"] = saved_mod
        else:
            sys.modules.pop("stick.secondfactor", None)
        if had_attr and saved_attr is not None:
            setattr(stick, "secondfactor", saved_attr)
        srv.stop()
