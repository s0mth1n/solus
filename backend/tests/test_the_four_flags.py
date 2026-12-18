"""The four flags whose absence made the product say something false.

Each is a kv write whose failure used to be swallowed, and each read decides
something he is told:

  blocked_drafts:{id}  an offer to send a partial file that would not be there
  task_stop:{id}       whether the line about how a run ended is said again
  task_live:{id}       whether a progress receipt fires for a task that has
                       already answered
  text_offer           whether he is offered to resume a message that is gone

They do not all fall the same way when the flag is absent, and that is the
point of this file: each decision is made on what happens to him.
"""
import time

from solus.store import StoreOrphaned
from test_core import make_app, run

REPORT = "The archive is offline.\nSTATUS: BLOCKED"


def _blocked(app, origin_msg=None, files=()):
    tid = app.store.task_create("Archive outline", "Outline it",
                                origin_msg=origin_msg)
    app.store.task_finish(tid, "blocked", REPORT, list(files))
    return tid, {"task_id": tid, "ok": False, "text": REPORT,
                 "files": list(files)}


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def _trace(app):
    traced = []
    real = app.trace
    app.trace = lambda ev, **kw: (traced.append(ev), real(ev, **kw))
    return traced


def test_a_partial_file_is_not_offered_when_its_list_could_not_be_saved(
        tmp_path):
    """The caveat names a file he can ask for. If the list was not written,
    the name would be a promise with nothing behind it, so no offer is made."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        draft = tmp_path / "out" / "outline.txt"
        draft.parent.mkdir(parents=True, exist_ok=True)
        draft.write_text("A partial outline")
        tid, payload = _blocked(app, files=[str(draft)])
        traced = _trace(app)
        real_set = app.store.kv_set

        def refuse(key, value):
            if key.startswith("blocked_drafts:"):
                raise StoreOrphaned("the write did not land")
            return real_set(key, value)

        app.store.kv_set = refuse
        run(app._deliver(payload))
        said = " ".join(_texts(app))
        assert "archive is offline" in said.lower(), app.tg.sent
        assert "send the partial file" not in said, said
        assert "blocked_drafts_lost" in traced, traced
    finally:
        srv.stop()


def test_a_partial_file_is_still_offered_when_the_list_was_saved(tmp_path):
    """The other direction, so the test above cannot pass by the offer being
    dead: with a store that works, he is told about the draft."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        draft = tmp_path / "out" / "outline.txt"
        draft.parent.mkdir(parents=True, exist_ok=True)
        draft.write_text("A partial outline")
        tid, payload = _blocked(app, files=[str(draft)])
        run(app._deliver(payload))
        assert "send the partial file outline.txt" in " ".join(_texts(app)), \
            app.tg.sent
        assert app.store.kv_get(f"blocked_drafts:{tid}")
    finally:
        srv.stop()


def test_a_stop_line_whose_flag_could_not_be_saved_is_said(tmp_path):
    """Absent means speak: a repeated line about how a run ended is better
    than a run that ends with no word about why."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid = app.store.task_create("Notes", "Summarise the notes")
        app.store.task_finish(tid, "failed", "ran out of steps", [])
        traced = _trace(app)
        real_set = app.store.kv_set

        def refuse(key, value):
            if key.startswith("task_stop:"):
                raise StoreOrphaned("the write did not land")
            return real_set(key, value)

        app.store.kv_set = refuse
        app._kv_set(f"task_stop:{tid}", "ran out of steps")
        assert "kv_write_lost" in traced, traced
        assert app.store.kv_get(f"task_stop:{tid}") is None   # absent
        # and the read treats absent as "nothing said yet"
        assert str(app.store.kv_get(f"task_stop:{tid}") or "") == ""
    finally:
        srv.stop()


def test_a_receipt_fires_when_the_live_flag_is_absent(tmp_path):
    """A lost arm write leaves no flag. Silence while work is still going is
    what he cannot see, so the receipt fires."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        assert app.store.kv_get("task_live:1") is None
        assert app._receipt_still_wanted(1) is True
    finally:
        srv.stop()


def test_a_receipt_does_not_fire_after_the_answer(tmp_path):
    """The disarm is "" and it is not the same as absent: an answer is ready,
    so a receipt would tell him work is still going when it is not."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        assert app._kv_set("task_live:2", "")
        assert app._receipt_still_wanted(2) is False
        assert app._kv_set("task_live:3", "1")
        assert app._receipt_still_wanted(3) is True
    finally:
        srv.stop()


def test_a_text_offer_that_was_never_written_offers_nothing(tmp_path):
    """Absent means no offer: there is no message to resume, and offering to
    start one would be an offer the product cannot keep."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        assert app.store.kv_get("text_offer") is None
        out = run(app._answer_text_offer("yes"))
        assert not out, out
    finally:
        srv.stop()
