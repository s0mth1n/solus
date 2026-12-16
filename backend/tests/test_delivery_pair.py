"""A HELD LINE TAKES ITS FILE WITH IT, AND AN ANSWER IS NEVER HELD.

Quiet hours exist so nothing arrives at 3am with no explanation. A document is
not a sentence: a file at midnight with a caption that is only its filename is
a notification he cannot read, and the line that explains it sitting in the
morning batch is the same delivery split in two.

So the rule is not "no files at night". It is: a line the window held takes
its attachment with it, and an answer to a request he made is not an
autonomous line - if he asks for a file at midnight he gets it at midnight,
with the sentence that answers him.
"""
import os
import tempfile
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from pypdf import PdfWriter

from test_core import _texts, make_app, run


def _app(tmp_path, hour):
    app, srv = make_app(tmp_path, [])
    tz = ZoneInfo(app.cfg.timezone)
    fixed = datetime(2026, 12, 17, hour, 0, tzinfo=tz)
    real = app._local_now
    app._local_now = lambda ts=None: (real(ts) if ts is not None else fixed)
    return app, srv


def _pdf(app, tid, name):
    d = os.path.join(app.cfg.data_dir, "out", f"w{tid}")
    os.makedirs(d, exist_ok=True)
    w = PdfWriter()
    for _ in range(20):
        w.add_blank_page(width=200, height=200)
    path = os.path.join(d, name)
    with open(path, "wb") as fh:
        w.write(fh)
    return path


def test_an_answer_at_midnight_goes_with_its_sentence(tmp_path):
    """He asked; the answer is not an autonomous line. The sentence and the
    file arrive together, at the hour he asked."""
    app, srv = _app(tmp_path, 0)
    tid = app.store.task_create("shopping list", "make me a shopping list "
                                "as a PDF", origin_msg=3)
    path = _pdf(app, tid, "shopping.pdf")
    run(app._deliver({"task_id": tid, "ok": True,
                      "text": "The list is ready.",
                      "files": [path]}))
    srv.stop()
    texts = _texts(app)
    docs = [b for k, b in app.tg.sent if k == "doc"]
    assert docs, app.tg.sent
    assert any("ready" in t for t in texts), texts


def test_a_held_line_does_not_send_its_file_alone(tmp_path):
    """No origin: nothing was asked for, so the window may hold it. The file
    goes with the line in the morning, never on its own at midnight."""
    app, srv = _app(tmp_path, 0)
    tid = app.store.task_create("nightly watch", "check the page and save a "
                                "PDF of it", origin_msg=None)
    path = _pdf(app, tid, "watch.pdf")
    run(app._deliver({"task_id": tid, "ok": True,
                      "text": "The page changed and I saved a copy.",
                      "files": [path]}))
    srv.stop()
    texts = _texts(app)
    docs = [b for k, b in app.tg.sent if k == "doc"]
    assert not docs, app.tg.sent
    assert not texts, texts
    # it is held rather than dropped, recorded against the held row the
    # morning flush reads - one record of the fact, not a second copy
    rows = app.store.held_all()
    assert rows, "the line was not held either"
    recs = [app.store.kv_get(f"held_files:{r['id']}") for r in rows]
    assert any(r and "watch.pdf" in r for r in recs), recs


def test_the_morning_flush_sends_the_held_file_with_its_line(tmp_path):
    """A held file the flush never sends is a file he never gets: the pair
    was held together, so the morning hands back both, in the order held."""
    app, srv = _app(tmp_path, 0)
    tid = app.store.task_create("nightly watch", "check the page and save a "
                                "PDF of it", origin_msg=None)
    path = _pdf(app, tid, "watch.pdf")
    run(app._deliver({"task_id": tid, "ok": True,
                      "text": "The page changed and I saved a copy.",
                      "files": [path]}))
    assert not [b for k, b in app.tg.sent if k == "doc"], app.tg.sent
    # morning: the flush runs outside the window
    tz = ZoneInfo(app.cfg.timezone)
    fixed = datetime(2026, 12, 17, 8, 0, tzinfo=tz)
    real = app._local_now
    app._local_now = lambda ts=None: (real(ts) if ts is not None else fixed)
    run(app._flush_held())
    srv.stop()
    docs = [b for k, b in app.tg.sent if k == "doc"]
    assert docs and "watch.pdf" in docs[-1], app.tg.sent
    texts = _texts(app)
    assert any("saved a copy" in t for t in texts), texts
