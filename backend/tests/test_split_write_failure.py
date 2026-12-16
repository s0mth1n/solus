"""The sentence for a box that cannot write the parts.

12-17: "I couldn't make parts of X just now, so nothing was sent." was in the
code and held by no test: replacing it with a generic line left the whole
suite green, so the third of the three split reasons had a sentence nothing
checked.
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


def test_the_write_failure_sentence_is_the_one_he_gets(tmp_path):
    """A box that cannot write the parts says so, not "more than 8 parts"."""
    app, srv, tid, p = _big(tmp_path)
    split_dir = os.path.join(app.cfg.data_dir, "out", "split")
    os.makedirs(os.path.dirname(split_dir), exist_ok=True)
    with open(split_dir, "wb") as f:    # a file where the parts folder goes
        f.write(b"not a folder")
    try:
        said = _deliver(app, tid, p)
        assert any("I couldn't make parts of big.bin just now, so nothing was "
                   "sent." in s for s in said), said
        assert not any("more than 8 parts" in s for s in said), said
    finally:
        srv.stop()
