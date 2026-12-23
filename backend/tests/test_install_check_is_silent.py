"""The install check proves the agent answers, without asking him to answer.

THE OLD CHECK ASKED HIM (main 12-17): it sent a Telegram message saying "reply
with one short line so the installer knows you can answer" and waited for a turn
that only his reply could create. Unattended it could never pass, so every
deploy declared a working box unfinished and cost him a message. These tests pin
the replacement: the app's own inbound handler, the answer read back from its
own record, and nothing sent to anybody.
"""
import asyncio
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stick import appapi, installcheck      # noqa: E402
from stick.store import Store               # noqa: E402


def _cfg(tmp_path) -> str:
    p = tmp_path / "config.yaml"
    os.environ["K1"] = "test"
    p.write_text("paths:\n  data: %s\n"
                 "providers:\n  - name: p1\n    base_url: http://127.0.0.1:9\n"
                 "    api_key_env: K1\n    model: m1\n"
                 "telegram:\n  allowed_users: [1]\n"
                 % tmp_path, encoding="utf-8")
    return str(p)


def _api(tmp_path, answer=True):
    """An AppAPI on an ephemeral port whose handler answers like the agent."""
    store = Store(str(tmp_path))
    tok = appapi.load_token(str(tmp_path))
    state = {"sent": []}

    async def on_message(item):
        state["sent"].append(item.get("text"))
        if answer:
            api.emit("reply", text="yes, I can answer")
        return {"ok": True}

    api = appapi.AppAPI(store, str(tmp_path), on_message=on_message,
                        token=tok, port=0)
    if not answer:
        # AN APP THAT DOES NOT ANSWER, modelled where the answer is written:
        # a check is answered by the app itself since 12-18, so "does not
        # answer" is the app recording nothing, not the model being silent.
        api.emit = lambda *a, **k: 0
    return api, state


def _run(tmp_path, answer=True, timeout=10, earlier=None, token_on_disk=None):
    """The app on its own loop in its own thread, the check on the main one.

    IN PRODUCTION THEY ARE TWO PROCESSES (12-17): the check is a separate
    `python -m stick --install-check` talking to a running agent over
    loopback. Run on one loop in one thread, the check's blocking HTTP waits
    for a server that cannot accept until it returns - a deadlock that says
    nothing about the product. So the test keeps the same two-party shape.

    `earlier` puts an agent row in the record before the check posts, the way
    a real box already holds every turn he has had.
    """
    cfgp = _cfg(tmp_path)
    api, state = _api(tmp_path, answer=answer)
    if earlier:
        api.emit("reply", text=earlier)
    if token_on_disk is not None:
        # the app has already captured its token; this is what the check will
        # read, and a mismatch is the box's real "stale app_token" case
        open(os.path.join(str(tmp_path), "app_token"), "w").write(token_on_disk)
    ready = threading.Event()
    box = {}

    def serve():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        loop.run_until_complete(api.start())
        box["loop"] = loop
        ready.set()
        loop.run_forever()

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    assert ready.wait(5), "the API never started"
    try:
        return installcheck.evidence(
            cfgp, timeout=timeout, base="http://127.0.0.1:%d" % api.port), state
    finally:
        box["loop"].call_soon_threadsafe(box["loop"].stop)
        t.join(5)


def test_it_proves_an_answer_through_the_apps_own_handler(tmp_path):
    """THE PROBE NEVER REACHES THE MODEL (main 12-18). It used to arrive as an
    ordinary inbound message: the model answered a sentence designed to be
    answered in one line, with no tool call behind it, and the exchange sat in
    his record. The app answers a check itself now, so on_message is never
    called and the check still proves the box answers."""
    (code, said), state = _run(tmp_path)
    assert code == 0, said
    assert state["sent"] == [], state
    assert "nothing was sent to him" in said, said
    # and his record carries no message from the probe
    rows = _history(tmp_path)
    assert not [r for r in rows if r[0] == "user"], rows
    # AND NO TASK WAS CREATED FOR IT (12-19, live): on the deployed box a
    # check that passed at 3.8s was a worker's sentence, not the box
    # answering - the probe became task 37 and was stored done. A check that
    # never reaches the model cannot become a task, and this is that claim
    # measured rather than argued.
    assert _tasks(tmp_path) == [], _tasks(tmp_path)
    # and that query can see a task when one exists - otherwise the line
    # above is an empty list from a query that could never have answered
    assert _tasks(tmp_path, insert="a worker task") == [(1, "a worker task")]


def _tasks(tmp_path, insert=None):
    st = Store(str(tmp_path))
    if insert:
        st.db.execute("INSERT INTO tasks (title, brief, status, created) "
                      "VALUES (?, ?, ?, ?)",
                      (insert, insert, "done", "2026-12-19T00:00:00"))
    return [tuple(r) for r in st.db.execute(
        "SELECT id, title FROM tasks ORDER BY id").fetchall()]


def _history(tmp_path):
    st = Store(str(tmp_path))
    return [tuple(r) for r in st.db.execute(
        "SELECT role, type, text FROM app_history ORDER BY id").fetchall()]


def test_an_app_that_does_not_answer_is_a_failure_not_a_pass(tmp_path):
    (code, said), state = _run(tmp_path, answer=False, timeout=3)
    assert code == 1, said
    assert "did not finish" in said, said
    # ONLY THE CODE, and the two facts behind it are pinned in their own
    # tests below (12-19). A test that reds on old code for two reasons can
    # go green for the wrong one: each of those is shown red-first alone.


def test_an_answer_that_arrived_before_our_message_is_not_our_evidence(
        tmp_path):
    """The record holds every turn he has had. Only a row newer than ours
    counts: an old answer sitting in history is not this box proving itself."""
    (code, said), state = _run(
        tmp_path, answer=False, timeout=3,
        earlier="an answer to something he sent earlier")
    assert code == 1, said
    assert "did not finish" in said, said
    # ONLY THE CODE, and the two facts behind it are pinned in their own
    # tests below (12-19). A test that reds on old code for two reasons can
    # go green for the wrong one: each of those is shown red-first alone.
def test_a_failed_check_never_reaches_the_model(tmp_path):
    """ONE REASON: the model's door is never opened. On the old code the probe
    was an ordinary inbound message, so this reds on sent == [] and nothing
    else in the test could have produced that."""
    (code, said), state = _run(tmp_path, answer=False, timeout=3)
    # PRECONDITION, not the claim: the probe has to have got as far as posting
    # and given up, or "nothing reached the model" is true because nothing ran.
    # This sentence is only written after the post loop, so it proves the door
    # was there to be walked through.
    assert "no answer reached the record" in said, (code, said)
    assert state["sent"] == [], (code, said, state)


def test_a_failed_check_says_how_many_posts_it_made(tmp_path):
    """ONE REASON: every attempt is its own post, and the failure says how
    many. The id used to be a slice of the sentence, so the second post was
    answered "deduped" and the check reported a replay instead of a count.
    A check that cannot be answered has to say what it tried."""
    (code, said), state = _run(tmp_path, answer=False, timeout=3)
    assert ("across %d post(s)" % installcheck.TRIES) in said, (code, said)


def _fake_cfg(tmp_path):
    """A config and an app_token for a fake app that is not appapi."""
    p = tmp_path / "fake"
    p.mkdir(exist_ok=True)
    os.environ["K1"] = "test"
    cfgp = tmp_path / "fake.yaml"
    cfgp.write_text("paths:\n  data: %s\n"
                    "providers:\n  - name: p1\n    base_url: http://127.0.0.1:9\n"
                    "    api_key_env: K1\n    model: m1\n"
                    "telegram:\n  allowed_users: [1]\n" % p, encoding="utf-8")
    (p / "app_token").write_text("tok", encoding="utf-8")
    return str(cfgp)


def _fake_app(refuse):
    """An app API with the two shapes the check reads, and one refusal.

    `refuse` says which call answers 401 with appapi's own body: "post" for
    /v1/message, "poll" for every history read after the first.
    """
    import json as _json
    from http.server import BaseHTTPRequestHandler, HTTPServer

    state = {"gets": 0}

    class H(BaseHTTPRequestHandler):
        def _send(self, code, obj):
            b = _json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):                       # noqa: N802
            # HEALTH IS NOT THIS FAKE'S SUBJECT (12-19): it used to answer
            # every GET with {"messages": []}, so it never said ok, and the
            # check's readiness wait - a wall-clock loop whose sleep this test
            # passes as a no-op - spun for READY_S, 60 seconds, before the
            # assertion it was written for ever ran. The test was 61s because
            # of a wait it was not testing. Answering health properly leaves
            # the refusal, which is the subject, and nothing else.
            if self.path.startswith("/v1/health"):
                return self._send(200, {"ok": True, "messages": []})
            state["gets"] += 1
            if refuse == "poll" and state["gets"] > 1:
                return self._send(401, {"ok": False, "error": "bad token"})
            return self._send(200, {"messages": []})

        def do_POST(self):                      # noqa: N802
            n = int(self.headers.get("Content-Length") or 0)
            self.rfile.read(n)
            if refuse == "post":
                return self._send(401, {"ok": False, "error": "bad token"})
            return self._send(200, {"ok": True, "msg_id": 6})

        def log_message(self, *a):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, "http://127.0.0.1:%d" % httpd.server_address[1]


def test_a_post_the_app_refuses_names_the_token_too(tmp_path):
    """A 401 on the post is the same fault as a 401 on the read."""
    cfgp = _fake_cfg(tmp_path)
    httpd, base = _fake_app("post")
    try:
        code, said = installcheck.evidence(cfgp, timeout=2, base=base,
                                           sleep=lambda s: None)
    finally:
        httpd.shutdown()
    assert code == 1, said
    assert "401" in said and "bad token" in said and "app_token" in said, said


def test_a_token_revoked_while_polling_is_not_a_slow_answer(tmp_path):
    """Polling a refusal for the whole timeout would call it "did not finish"."""
    cfgp = _fake_cfg(tmp_path)
    httpd, base = _fake_app("poll")
    try:
        code, said = installcheck.evidence(cfgp, timeout=2, base=base,
                                           sleep=lambda s: None)
    finally:
        httpd.shutdown()
    assert code == 1, said
    assert "401" in said and "bad token" in said, said
    assert "did not finish" not in said, said


def test_a_token_the_app_refuses_is_named_as_the_problem(tmp_path):
    """The app is up and refusing us. Say that, and carry its own words.

    A stale app_token on a box whose app is running fine is the case this
    exists for. HTTPError subclasses URLError, so a 401 on the first read used
    to fall into the not-listening clause and come back as "the app API is not
    listening on ...": the reader goes to look at a process that never
    stopped. The app here is listening; it answers 401 and "bad token".
    """
    (code, said), state = _run(tmp_path, timeout=2,
                               token_on_disk="not-the-token")
    assert code == 1, said
    assert "not listening" not in said, said
    assert "401" in said, said
    assert "bad token" in said, said          # appapi's own words
    assert "app_token" in said, said          # and what to go and fix


def test_no_token_is_blocked_and_blocked_is_not_a_failure(tmp_path):
    cfgp = _cfg(tmp_path)
    code, said = installcheck.evidence(cfgp, timeout=1)
    assert code == 3, said
    assert "no token" in said, said


def test_it_never_opens_the_live_store(tmp_path):
    """The check's only reader is HTTP. A store open while the agent holds the
    dir is what unlinked the -wal/-shm at 06:15:20 on 12-17."""
    src = open(installcheck.__file__, encoding="utf-8").read()
    assert "sqlite3" not in src, "installcheck must not touch the store"
