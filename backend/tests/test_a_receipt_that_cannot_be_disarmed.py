"""A receipt the store refused to disarm does not fire for a finished task.

The progress receipt is armed when a run starts and disarmed the moment an
answer is ready, because a receipt after the answer tells him work is still
going when it is not. The disarm was a swallowed write: with the store
refusing it, the row kept reading "1" and the receipt fired anyway.
"""
from solus.store import StoreOrphaned
from test_core import make_app


def test_a_receipt_that_cannot_be_disarmed_does_not_fire(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid = app.store.task_create("Fare check", "check the fare",
                                    origin_msg=7)
        app._note_live(tid, True)                 # the run started
        assert app._receipt_still_wanted(tid) is True
        real_set = app.store.kv_set

        def refuse(key, value):
            if key.startswith("task_live:"):
                raise StoreOrphaned("the write did not land")
            return real_set(key, value)

        app.store.kv_set = refuse
        try:
            app._note_live(tid, False)            # an answer is ready
        finally:
            app.store.kv_set = real_set
        assert app.store.kv_get(f"task_live:{tid}") == "1", \
            "the disarm landed, so this is not the state the test names"
        assert app._receipt_still_wanted(tid) is False, \
            "the receipt would fire for a task whose answer already went"
    finally:
        srv.stop()
