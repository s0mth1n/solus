"""Delegate dedupe folds only a repeated ask. Two parallel jobs from one
message - even with the same output filename - stay two tasks, and a
model double-call still returns the first task."""
import sys, os

sys.path.insert(0, os.path.dirname(__file__))
from test_core import make_app, run  # noqa: E402


def _app(tmp_path):
    # enough worker-lane entries for every task the test starts
    return make_app(tmp_path, {"worker": [{"content": "done"}] * 8})


def test_two_parallel_asks_one_message_make_two_tasks(tmp_path):
    app, srv = _app(tmp_path)

    async def go():
        a = await app.delegate("write alpha file",
                               "write ALPHA to out/r.txt", origin=5)
        b = await app.delegate("write bravo file",
                               "write BRAVO to out/r.txt", origin=5)
        return a, b

    a, b = run(go())
    assert a > 0 and b > 0 and a != b
    srv.stop()


def test_same_title_different_content_stays_two_tasks(tmp_path):
    app, srv = _app(tmp_path)

    async def go():
        a = await app.delegate("write the file",
                               "write ALPHA to out/r.txt", origin=5)
        b = await app.delegate("write the file",
                               "write BRAVO to out/r.txt", origin=6)
        return a, b

    a, b = run(go())
    assert a != b
    srv.stop()


def test_double_call_same_ask_still_folds(tmp_path):
    app, srv = _app(tmp_path)

    async def go():
        a = await app.delegate("write alpha file",
                               "write ALPHA to out/r.txt", origin=5)
        b = await app.delegate("write alpha file",
                               "write ALPHA to out/r.txt", origin=5)
        return a, b

    a, b = run(go())
    assert a == b
    srv.stop()


def test_identical_reask_while_running_still_folds(tmp_path):
    app, srv = _app(tmp_path)

    async def go():
        a = await app.delegate("write the file",
                               "write ALPHA to out/r.txt", origin=5)
        b = await app.delegate("write the file",
                               "write ALPHA to out/r.txt", origin=6)
        return a, b

    a, b = run(go())
    assert a == b
    srv.stop()
