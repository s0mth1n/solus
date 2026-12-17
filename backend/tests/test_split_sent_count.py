"""What a split delivery says happened, and what did happen.

Two sentences, both checked against the delivery itself:

12-17: "Sent in 2 parts: join them with `cat big.bin.part* > big.bin`" went
out after the second part had failed to send. The number was parts made, not
parts sent, and the join line would have built him a truncated file.

12-17: the write-failure sentence - "I couldn't make parts of X just now, so
nothing was sent." - was in the code and held by no test: replacing it with a
generic line left the whole suite green.
"""
import os

from test_core import make_app, run
from test_file_delivery import _capture_text


def _big(tmp):
    app, srv = make_app(tmp, [])
    app.cfg.quiet_start = 1
    app.cfg.quiet_end = 1
    tid = app.store.task_create("big file", "send it")
    d = os.path.join(app.cfg.data_dir, "out", f"w{tid}")
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, "big.bin")
    with open(p, "wb") as f:
        f.truncate(51 * 1024 * 1024)
    return app, srv, tid, p


def _deliver(app, tid, p):
    sent = _capture_text(app)
    run(app._deliver({"task_id": tid, "ok": True, "text": "here", "files": [p]}))
    return sent


def test_a_part_that_failed_is_not_counted_as_sent(tmp_path):
    app, srv, tid, p = _big(tmp_path)
    try:
        calls = {"n": 0}
        orig = app._send_document

        async def flaky(path, name):
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("telegram said 400")
            return await orig(path, name)

        app._send_document = flaky
        said = _deliver(app, tid, p)
        assert not [s for s in said if "join them with" in s], said
        assert any("1 of 2 parts went out" in s for s in said), said
    finally:
        srv.stop()


def test_every_part_sent_still_gives_the_join_line(tmp_path):
    app, srv, tid, p = _big(tmp_path)
    try:
        said = _deliver(app, tid, p)
        assert any("Sent in 2 parts" in s and "join them with" in s
                   for s in said), said
    finally:
        srv.stop()


def test_a_part_the_transport_queued_is_not_counted_as_sent(tmp_path):
    """A FALSE FROM A PART IS NOT A SENT PART (12-17). The raising case above
    was the only one held. A part the transport did not take and queued comes
    back False, and it was counted in `sent` and in the "N of M" line - the
    same sentence, one failure mode over."""
    app, srv, tid, p = _big(tmp_path)
    try:
        calls = {"n": 0}
        orig = app._send_document

        async def queued(path, name):
            calls["n"] += 1
            if calls["n"] == 2:
                return False
            return await orig(path, name)

        app._send_document = queued
        said = _deliver(app, tid, p)
        assert not [s for s in said if "join them with" in s], said
        assert any("1 of 2 parts went out" in s for s in said), said
    finally:
        srv.stop()
