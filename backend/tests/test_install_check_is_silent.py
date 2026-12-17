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

from solus import appapi, installcheck      # noqa: E402
from solus.store import Store               # noqa: E402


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
    return api, state


def _run(tmp_path, answer=True, timeout=10, earlier=None):
    """The app on its own loop in its own thread, the check on the main one.

    IN PRODUCTION THEY ARE TWO PROCESSES (12-17): the check is a separate
    `python -m solus --install-check` talking to a running agent over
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
    (code, said), state = _run(tmp_path)
    assert code == 0, said
    assert len(state["sent"]) == 1, state
    assert state["sent"][0].startswith("install check "), state
    assert "nothing was sent to him" in said, said


def test_an_app_that_does_not_answer_is_a_failure_not_a_pass(tmp_path):
    (code, said), state = _run(tmp_path, answer=False, timeout=3)
    assert code == 1, said
    assert "did not finish" in said, said
    assert len(state["sent"]) == 1, state


def test_an_answer_that_arrived_before_our_message_is_not_our_evidence(
        tmp_path):
    """The record holds every turn he has had. Only a row newer than ours
    counts: an old answer sitting in history is not this box proving itself."""
    (code, said), state = _run(
        tmp_path, answer=False, timeout=3,
        earlier="an answer to something he sent earlier")
    assert code == 1, said
    assert "did not finish" in said, said
    assert len(state["sent"]) == 1, state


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
