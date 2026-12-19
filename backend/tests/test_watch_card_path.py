"""The card path end to end: the watch a card creates can be stopped (12-16).

A watch with an action is created behind an approval card - _watch_add raises
it, and on a yes the row is written. The defect row 42 records is that a watch
created that way could not be found by watch_stop. The cause was the handle,
not the creation: the ack said "watch #1 set: ...", the reply passes the
outgoing id scrubber, and the "#1" was removed, so the card gave him no id to
stop it by. The words path was the only visible one, and a watch whose url,
pattern, action and topic share no word with what he says falls through it.

This walks the path a person walks: create with the card approved, read what
he is told, take the id out of it, stop by that id.
"""
import asyncio
import os
import re
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from solus import outgoing
from solus.tools import ToolContext, run_tool
from test_core import make_app, run


@pytest.fixture(autouse=True)
def _example_com_is_a_page_not_the_internet(monkeypatch):
    """The baseline fetch answers from here, through the real guard.

    THESE TESTS FAILED ON THE HOST, NOT ON THE CARD (main 12-19). Arming a
    url watch makes one baseline fetch through egress.guarded_get, which
    resolves the name first; in a container with no outbound DNS that is
    "I will not fetch https://example.com/p?x=1 ... The watch was not set",
    so nothing was armed and every id/stop assertion after it cascaded. On a
    laptop the same tests passed by fetching the real example.com - a unit
    test of the card path reaching the internet.

    So the name answers one public address and the GET returns a page. The
    address rule, the pin and the record still run; only the resolver and
    the wire are replaced, the seam tests/test_web_research.py uses. Every
    other request (the fake Telegram server) goes to the real client.
    """
    import socket

    import httpx
    real_dns = socket.getaddrinfo
    real_get = httpx.AsyncClient.get

    def fake_dns(host, port=None, *a, **kw):
        if (host or "").lower().rstrip(".") == "example.com":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                     ("93.184.216.34", port or 0))]
        return real_dns(host, port, *a, **kw)

    async def get(self, url, **kw):
        if httpx.URL(str(url)).host == "example.com":
            return httpx.Response(200, text="<html><body>price 100</body></html>",
                                  request=httpx.Request("GET", str(url)))
        return await real_get(self, url, **kw)

    monkeypatch.setattr(socket, "getaddrinfo", fake_dns)
    monkeypatch.setattr(httpx.AsyncClient, "get", get)


def _app(tmp_path):
    return make_app(tmp_path, {"front": [], "worker": []})


def _card_approved(app):
    async def granted(cmd, action_key="", **kw):
        return True
    app._ask_request = granted


def test_a_card_created_watch_gives_him_an_id_he_can_stop_it_with(tmp_path):
    app, srv = _app(tmp_path)
    try:
        _card_approved(app)
        ctx = ToolContext(app.cfg, app.store)
        ack = run(run_tool("watch", {"url": "https://example.com/p?x=1",
                                     "mode": "changed",
                                     "action": "run the task and tell him",
                                     "every_minutes": 60}, ctx, app=app))
        # what leaves for him, not what the tool returned
        seen, _changed = outgoing.apply(ack)
        m = re.search(r"id (\d+)", seen)
        assert m, seen
        wid = int(m.group(1))
        # the listing agrees with the ack
        assert [w["id"] for w in app.store.watch_list()] == [wid]
        # and the id the ack gave him is the id the stop takes
        out = run(run_tool("watch_stop", {"watch_id": wid}, ctx, app=app))
        assert out.startswith("watch stopped"), out
        assert app.store.watch_list() == []
    finally:
        srv.stop()


def test_the_card_names_what_it_is_arming(tmp_path):
    """The card is what he approves, so it has to say what will run."""
    app, srv = _app(tmp_path)
    try:
        asked = []

        async def granted(cmd, action_key="", **kw):
            asked.append(cmd)
            return True
        app._ask_request = granted
        ctx = ToolContext(app.cfg, app.store)
        run(run_tool("watch", {"url": "https://example.com/p?x=1",
                               "mode": "changed",
                               "action": "run the task and tell him",
                               "every_minutes": 60}, ctx, app=app))
        assert asked and "run the task and tell him" in asked[0], asked
    finally:
        srv.stop()


def test_the_words_path_finds_a_card_created_watch(tmp_path):
    """The second way to stop it: the words on the card. A card-created
    watch has a url, a pattern, an action and a topic, and watch_stop matches
    any of them - so the url the card showed him is enough to find it without
    the id. This is the route the file's own docstring says can fall through,
    pinned so it stays."""
    app, srv = _app(tmp_path)
    try:
        _card_approved(app)
        ctx = ToolContext(app.cfg, app.store)
        run(run_tool("watch", {"url": "https://example.com/p?x=1",
                               "mode": "changed",
                               "action": "run the task and tell him",
                               "every_minutes": 60}, ctx, app=app))
        out = run(run_tool("watch_stop", {"query": "stop the example watch"},
                           ctx, app=app))
        assert out.startswith("watch stopped"), out
        assert app.store.watch_list() == []
    finally:
        srv.stop()


async def _drive(app, ctx, answer):
    """One event loop, the whole route: ask, wait for the card, tap it, let
    the call finish. Split across loops the parked ask is cancelled and its
    card closed, which is not the path a person walks."""
    task = asyncio.create_task(run_tool(
        "watch", {"url": "https://example.com/p?x=1", "mode": "changed",
                  "action": "run the task and tell him",
                  "every_minutes": 60}, ctx, app=app))
    rid = None
    for _ in range(300):
        # mid lands right after the card is sent; the tap needs it
        for k, pend in list(app.pending_approvals.items()):
            if pend.get("mid"):
                rid = k
                break
        if rid is not None:
            break
        await asyncio.sleep(0.02)
    assert rid is not None, "no card was raised"
    armed_before = list(app.store.watch_list())
    mid = app.pending_approvals[rid]["mid"]
    await app._callback({"callback_id": "c1",
                         "data": answer.format(rid=rid), "message_id": mid})
    out = await asyncio.wait_for(task, timeout=20)
    edits = [str(t) for k, t in app.tg.sent if k == "edit"]
    return {"out": out, "armed_before": armed_before, "edits": edits,
            "watches": app.store.watch_list()}


def test_the_real_tap_sets_the_watch_and_the_reply_names_the_id(tmp_path):
    """THE ROUTE THAT ACTUALLY RUNS (main 12-17). Every other test here stubs
    _ask_request, so the callback, the card's edit and the id he reads were
    covered by nothing - which is how the '#' scrub survived in the first
    place. This taps the card for real and takes the id off the reply."""
    app, srv = _app(tmp_path)
    try:
        ctx = ToolContext(app.cfg, app.store)
        got = run(_drive(app, ctx, "ap:{rid}"))
        # a card is a question, not a watch: nothing is armed until he taps
        assert got["armed_before"] == []
        assert got["out"].startswith("watch set (id "), got["out"]
        assert len(got["watches"]) == 1, got["watches"]
        wid = got["watches"][0]["id"]
        # the reply to his tap names the handle he needs, and it survives
        # the outgoing guard: the '#1' shape was what hid it the first time
        named = [t for t in got["edits"] if f"Watch id {wid}" in t]
        assert named, got["edits"]
        seen, _changed = outgoing.apply(named[-1])
        assert f"Watch id {wid}" in seen, seen
        # and that id is the id the stop takes
        stopped = run(run_tool("watch_stop", {"watch_id": wid}, ctx, app=app))
        assert stopped.startswith("watch stopped"), stopped
        assert app.store.watch_list() == []
    finally:
        srv.stop()


def test_a_denied_card_leaves_no_watch_behind(tmp_path):
    """The other answer to the same card: nothing armed, nothing to stop."""
    app, srv = _app(tmp_path)
    try:
        ctx = ToolContext(app.cfg, app.store)
        got = run(_drive(app, ctx, "deny:{rid}"))
        assert got["out"].startswith("denied"), got["out"]
        assert got["watches"] == []
    finally:
        srv.stop()


def test_a_bare_pronoun_stops_the_one_watch_he_has(tmp_path):
    """He set a watch from a card and says "stop it".

    ONE CANDIDATE MEANS THE PRONOUN HAS AN ANSWER (main 12-17). This used to
    refuse with a pointer to /watches even when there was exactly one watch
    to mean - the same complaint he made about a bare "resume" with one
    parked task. It stops the only watch now; the refusal stays for two or
    more, where there is a real choice, and that is the test below.
    """
    app, srv = _app(tmp_path)
    try:
        _card_approved(app)
        ctx = ToolContext(app.cfg, app.store)
        run(run_tool("watch", {"url": "https://example.com/p?x=1",
                               "mode": "changed",
                               "action": "run the task and tell him",
                               "every_minutes": 60}, ctx, app=app))
        out = run(run_tool("watch_stop", {"query": "stop it"}, ctx, app=app))
        assert out.startswith("watch stopped"), out
        assert "example.com/p?x=1" in out, out
        assert app.store.watch_list() == [], app.store.watch_list()
    finally:
        srv.stop()


def test_a_bare_pronoun_with_two_watches_says_where_to_look(tmp_path):
    """Two candidates is a real choice, so the refusal and the pointer stay."""
    app, srv = _app(tmp_path)
    try:
        _card_approved(app)
        ctx = ToolContext(app.cfg, app.store)
        for i in (1, 2):
            run(run_tool("watch", {"url": f"https://example.com/p?x={i}",
                                   "mode": "changed",
                                   "action": "run the task and tell him",
                                   "every_minutes": 60}, ctx, app=app))
        out = run(run_tool("watch_stop", {"query": "stop it"}, ctx, app=app))
        assert out.startswith("error"), out
        assert "/watches" in out, out
        # a refusal stops nothing
        assert len(app.store.watch_list()) == 2, app.store.watch_list()
    finally:
        srv.stop()
