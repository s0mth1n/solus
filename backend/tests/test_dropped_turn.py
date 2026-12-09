"""Dogfood 12-09 concurrency findings: two jobs sent together died when
the front turn hit its 240s cap - "That turn took way too long, so I
dropped it" and the jobs never ran. A dropped turn is retried once on
its own, then surfaced as resumable via a bare "retry"; never lost."""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from test_fixes import make_app, run  # noqa: E402


def _sent(app):
    return [b for k, b in app.tg.sent if k == "text"]


def test_dropped_turn_retries_itself_once(tmp_path):
    """The first model call outlives the turn cap; the retry answers on
    its own without the owner resending anything."""
    app, srv = make_app(tmp_path, {
        "front": [{"delay": 3, "content": "too slow"},
                  {"content": "apple, banana, cherry, date, fig"}],
        "quick": []})
    app.cfg.burst_debounce = 0
    app.cfg.chain_hold = 0
    app.cfg.front_timeout = 1

    async def go():
        # a start-anchored work verb fast-delegates in code now; a
        # plain front-answered ask keeps the drop/retry machinery
        # on the path this pin exercises
        await app.handle({"text": "name 5 fruits", "message_id": 1})
        for _ in range(400):
            if any("apple, banana" in t for t in _sent(app)):
                return
            await asyncio.sleep(0.05)
        raise AssertionError(f"retry never answered: {_sent(app)}")
    run(asyncio.wait_for(go(), timeout=30))
    texts = _sent(app)
    assert any("took way too long" in t and "Retrying" in t
               for t in texts), texts
    assert any("apple, banana" in t for t in texts), texts
    assert sum(1 for t in texts if "took way too long" in t) == 1, texts
    srv.stop()


def test_second_drop_surfaces_resumable_and_retry_command_runs(tmp_path):
    """A turn that outlives the cap twice is not dropped into the void:
    the note keeps the request, and a bare 'retry' runs it."""
    app, srv = make_app(tmp_path, {
        "front": [{"delay": 3, "content": "too slow"},
                  {"delay": 3, "content": "still too slow"},
                  {"content": "apple pie"}],
        "quick": []})
    app.cfg.burst_debounce = 0
    app.cfg.chain_hold = 0
    app.cfg.front_timeout = 1

    async def go():
        # a start-anchored work verb fast-delegates in code now; a
        # plain front-answered ask keeps the drop/retry machinery
        # on the path this pin exercises
        await app.handle({"text": "name 5 fruits", "message_id": 1})
        for _ in range(400):
            if any("say 'retry'" in t for t in _sent(app)):
                break
            await asyncio.sleep(0.05)
        else:
            raise AssertionError(f"no resumable note: {_sent(app)}")
        await app.handle({"text": "retry", "message_id": 2})
        for _ in range(400):
            if any("apple pie" in t for t in _sent(app)):
                return
            await asyncio.sleep(0.05)
        raise AssertionError(f"retry command never ran: {_sent(app)}")
    run(asyncio.wait_for(go(), timeout=30))
    texts = _sent(app)
    assert sum(1 for t in texts if "took way too long" in t) == 2, texts
    assert any("Retrying: name 5 fruits" in t for t in texts), texts
    assert any("apple pie" in t for t in texts), texts
    srv.stop()


def test_retry_command_with_nothing_dropped(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "quick": []})
    app.cfg.burst_debounce = 0

    async def go():
        await app.handle({"text": "retry", "message_id": 1})
    run(asyncio.wait_for(go(), timeout=15))
    assert any("Nothing dropped to retry." in t for t in _sent(app)), \
        _sent(app)
    srv.stop()
