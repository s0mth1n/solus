"""Watches: a baseline, a hash, and silence unless something really changed.

Every case here goes through the real front door (his message -> the front
turn -> the watch tool) against a real HTTP server on 127.0.0.1, and moves the
clock by hand (`_check_watch(w, now=...)`) rather than sleeping. The point of
the row is what he HEARS: one message when the page changed, naming what
changed and proving it with the two hashes, nothing at all when it did not,
and growing gaps instead of a tight retry loop when the site fails or
throttles.
"""
import hashlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from stick import egress, tools
from search_fake import install_fake_search
from test_core import make_app, run


@pytest.fixture(autouse=True)
def _this_box_can_serve_the_page():
    """A watch now refuses a private address however the URL was written, and
    the only server a test can run is on 127.0.0.1. The address rule itself is
    tests/test_egress.py's subject - what is left for these tests is what the
    watch SAYS about a body it really fetched, so the verdict is lifted here
    and only here, while the socket still goes to the answer it resolved to.
    """
    real = egress.resolve_addresses

    def permissive(host, declared=False):
        answers, _why = real(host, declared)
        return answers, ""

    egress.resolve_addresses = permissive
    try:
        yield real          # a test that wants the rule back puts it back
    finally:
        egress.resolve_addresses = real


class PageServer:
    """A page whose body, status and Retry-After the test controls, and which
    counts the requests it was asked for."""

    def __init__(self, body="price 100 rupees", status=200, retry_after=None):
        self.body = body
        self.status = status
        self.retry_after = retry_after
        self.requests = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):                      # noqa: N802
                outer.requests += 1
                payload = outer.body.encode()
                self.send_response(outer.status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                if outer.retry_after is not None:
                    self.send_header("Retry-After", str(outer.retry_after))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *a):             # keep the test output clean
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}/page"

    def stop(self):
        self.httpd.shutdown()


def _arm(tmp_path, args, words="watch this for me"):
    """Arm a watch the way he does: one message through the front turn."""
    app, srv = make_app(tmp_path, [
        {"tool_calls": [("watch", args)]},
        {"content": "Watching it."},
    ])
    run(app.handle({"text": words, "message_id": 1}))
    srv.stop()
    return app


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def _check(app, now):
    w = app.store.watch_list()[0]
    run(app._check_watch(w, now=now))
    return app.store.watch_list()[0] if app.store.watch_list() else None


# ---- the baseline, and the silence it buys ----

def test_the_front_door_arms_a_watch_and_the_first_check_says_nothing(tmp_path):
    page = PageServer("price 100 rupees")
    app = _arm(tmp_path, {"url": page.url, "mode": "changed",
                          "every_minutes": 30})
    rows = app.store.watch_list()
    assert len(rows) == 1 and rows[0]["mode"] == "changed"
    assert rows[0]["kind"] == "url" and rows[0]["state"]
    assert _texts(app) == ["Watching it."]      # nothing about the page yet
    before = page.requests
    _check(app, time.time() + 1800)             # same page again
    assert _texts(app) == ["Watching it."]
    assert page.requests == before + 1          # it did look
    page.stop()


def test_a_change_is_one_message_naming_it_with_both_hashes(tmp_path):
    page = PageServer("price 100 rupees")
    app = _arm(tmp_path, {"url": page.url, "mode": "changed",
                          "every_minutes": 30})
    old_hash = app.store.watch_list()[0]["state"]
    page.body = "<html><body>price 80 rupees</body></html>"
    t = time.time() + 1800
    row = _check(app, t)
    fired = [x for x in _texts(app) if "changed" in x]
    assert len(fired) == 1, _texts(app)
    msg = fired[0]
    assert old_hash in msg and row["state"] in msg          # the proof
    assert "price 80" in msg                                 # what changed
    assert "100" in msg                                      # and what went
    assert row["state"] == hashlib.sha256(
        "price 80 rupees".encode()).hexdigest()[:16]
    # the same page again: silence, not a repeat
    _check(app, t + 1800)
    assert len([x for x in _texts(app) if "changed" in x]) == 1
    page.stop()


def test_the_baseline_survives_a_restart(tmp_path):
    page = PageServer("version 1")
    app = _arm(tmp_path, {"url": page.url, "mode": "changed",
                          "every_minutes": 30})
    baseline = app.store.watch_list()[0]["state"]
    # a restart: a new app on the same database, nothing carried in memory
    app2, srv2 = make_app(tmp_path, [])
    rows = app2.store.watch_list()
    assert len(rows) == 1 and rows[0]["state"] == baseline
    srv2.stop()
    page.body = "version 2"
    t = time.time() + 1800
    run(app2._check_watch(rows[0], now=t))
    fired = [b for k, b in app2.tg.sent if k == "text" and "changed" in b]
    assert len(fired) == 1 and "version 2" in fired[0]
    page.stop()


# ---- a site that fails or throttles backs off ----

def test_a_throttled_site_backs_off_with_growing_gaps(tmp_path):
    page = PageServer("busy", status=429, retry_after=600)
    app = _arm(tmp_path, {"url": page.url, "mode": "changed",
                          "every_minutes": 30})
    t = time.time()
    gaps = []
    for i in range(3):
        row = _check(app, t)
        assert row is not None and row["failures"] == i + 1
        gaps.append(row["next_due"] - t)
        # NEVER A TIGHT LOOP: right after a failure the watch is not due
        assert app.store.watches_due(t + 1) == []
        t = row["next_due"]
    assert gaps[0] >= 600                       # the site's own Retry-After
    assert gaps[1] > gaps[0] and gaps[2] > gaps[1]
    # a throttle is not a change: nothing was reported as one
    assert not [x for x in _texts(app) if "changed" in x]
    page.stop()


def test_a_broken_site_never_reads_as_a_change(tmp_path):
    page = PageServer("price 100")
    app = _arm(tmp_path, {"url": page.url, "mode": "changed",
                          "every_minutes": 30})
    page.status, page.body = 500, "internal error, please try later"
    row = _check(app, time.time() + 1800)
    assert row["failures"] == 1
    assert not [x for x in _texts(app) if "changed" in x]
    page.status, page.body = 200, "price 100"
    row = _check(app, row["next_due"])
    assert row["failures"] == 0 and row["state"]      # recovered, still quiet
    assert not [x for x in _texts(app) if "changed" in x]
    page.stop()


def test_five_failures_retire_the_watch(tmp_path):
    page = PageServer("down", status=503)
    app = _arm(tmp_path, {"url": page.url, "mode": "changed",
                          "every_minutes": 30})
    t = time.time()
    for _ in range(5):
        w = app.store.watch_list()[0]
        run(app._check_watch(w, now=t))
        t = w["next_due"]
        if not app.store.watch_list():
            break
    assert app.store.watch_list() == []
    assert any("keeps failing" in x for x in _texts(app))
    page.stop()


# ---- removal ----

def test_a_removed_watch_stops_cleanly(tmp_path):
    page = PageServer("price 100")
    app, srv = make_app(tmp_path, [
        {"tool_calls": [("watch", {"url": page.url, "mode": "changed",
                                   "every_minutes": 30})]},
        {"content": "Watching it."},
        {"tool_calls": [("watch_stop", {"watch_id": 1})]},
        {"content": "Stopped."},
    ])
    run(app.handle({"text": "watch this page", "message_id": 1}))
    assert len(app.store.watch_list()) == 1
    run(app.handle({"text": "take that price watch off, I do not need it any more", "message_id": 2}))
    assert app.store.watch_list() == []
    srv.stop()
    before = page.requests
    page.body = "price 20"
    assert app.store.watches_due(time.time() + 10 ** 6) == []
    assert not [x for x in _texts(app) if "changed" in x]
    assert page.requests == before              # nothing was fetched again
    page.stop()


# ---- a topic, not a page ----

def test_a_topic_watch_names_results_that_were_not_there(tmp_path, monkeypatch):
    page = PageServer("unused")                 # the app needs a model server
    app, srv = make_app(tmp_path, [])
    prov = install_fake_search(monkeypatch, app.cfg, results=[
        "Stick 1.0 released - https://news.example/stick-1",
    ])
    out = run(tools.run_tool(
        "watch", {"mode": "topic", "topic": "stick agent release",
                  "every_minutes": 30},
        tools.ToolContext(app.cfg, app.store), app=app))
    assert "watch set (id " in out and "baseline" in out, out
    row = app.store.watch_list()[0]
    assert row["kind"] == "topic" and row["topic"] == "stick agent release"
    assert row["url"] == ""
    t = time.time() + 1800
    run(app._check_watch(row, now=t))           # first check: the baseline
    assert not [x for x in _texts(app) if "Watch fired" in x]
    prov.results = [
        "Stick 1.0 released - https://news.example/stick-1",
        "Stick 1.1 beta - https://news.example/stick-11",
    ]
    row = app.store.watch_list()[0]
    run(app._check_watch(row, now=t + 1800))
    fired = [x for x in _texts(app) if "new results" in x]
    assert len(fired) == 1, _texts(app)
    assert "Stick 1.1 beta" in fired[0] and "stick-11" in fired[0]
    row = app.store.watch_list()[0]
    run(app._check_watch(row, now=t + 3600))    # same results again: silence
    assert len([x for x in _texts(app) if "new results" in x]) == 1
    srv.stop()
    page.stop()


def test_a_topic_watch_needs_its_words_and_no_url(tmp_path):
    app, srv = make_app(tmp_path, [])
    ctx = tools.ToolContext(app.cfg, app.store)
    out = run(tools.run_tool("watch", {"mode": "topic"},
                             ctx, app=app))
    assert "needs the words" in out
    out = run(tools.run_tool("watch", {"mode": "topic", "topic": "x",
                                       "url": "https://example.com"},
                             ctx, app=app))
    assert "takes a topic, not a url" in out
    assert app.store.watch_list() == []
    srv.stop()


# ---- and the address rule still holds where it matters ----

def test_a_watch_on_a_private_page_is_refused_and_never_fetched(
        tmp_path, _this_box_can_serve_the_page):
    """The baseline fetch is where a watch reaches the network first, so the
    refusal has to land there: nothing fetched, nothing armed."""
    egress.resolve_addresses = _this_box_can_serve_the_page
    page = PageServer("INTERNAL-ADMIN-PAGE")
    app = _arm(tmp_path, {"url": page.url, "mode": "changed",
                          "every_minutes": 30})
    assert app.store.watch_list() == []
    assert page.requests == 0
