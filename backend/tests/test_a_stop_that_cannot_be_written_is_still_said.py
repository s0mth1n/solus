"""A stop line the store refused is still the line he reads.

The sentence for a run that stopped early comes from task_stop:{id}, written
where the run ended. The write was swallowed, so with the store refusing it
the delivery read nothing and fell back to the worker's own shrug: a run that
ran out of steps reached him as "something broke on my side". The record is
kept in this process too, the same shape as a lost delivered mark.
"""
from stick.store import StoreOrphaned
from test_core import make_app, run


def _texts(app):
    return [t for k, t in app.tg.sent if k == "text"]


def test_a_stop_that_cannot_be_written_is_still_said(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid = app.store.task_create("Fare check", "check the fare",
                                    origin_msg=7)
        real_set = app.store.kv_set

        def refuse(key, value):
            if key.startswith("task_stop:"):
                raise StoreOrphaned("the write did not land")
            return real_set(key, value)

        app.store.kv_set = refuse
        try:
            app._note_stop(tid, "steps")
        finally:
            app.store.kv_set = real_set
        assert not app.store.kv_get(f"task_stop:{tid}", ""), \
            "the write landed, so this is not the state the test names"
        # the worker left nothing usable, so the stop is the whole sentence
        app.store.task_finish(tid, "failed", "Couldn't finish.", [])
        run(app._deliver({"task_id": tid, "ok": False,
                          "text": "Couldn't finish.", "files": []}))
        texts = _texts(app)
        assert texts, texts
        assert "ran out of steps" in texts[0].lower(), texts[0]
        assert "something broke on my side" not in texts[0].lower(), texts[0]
    finally:
        srv.stop()
