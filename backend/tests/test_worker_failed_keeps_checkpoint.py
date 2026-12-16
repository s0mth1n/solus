"""A row that ends through the funnel keeps the checkpoint a retry needs.

The silence audit's fix replaced a bare UPDATE in _verified_result with
store.task_finish. That is the right funnel - it is what records a finish, it
clears the checkpoint, and it is what every reader of a finished row is written
against. But the bare UPDATE it replaced left the checkpoint in place, and that
was not an accident worth losing: a task marked failed because a worker's CLAIM
could not be backed is retryable, and task_reopen resumes it from the
checkpoint. So the funnel takes keep_checkpoint, this path passes it, and the
default - a finished task never resumes - is unchanged for every other caller
(main 12-16).
"""

import json

from test_core import make_app


def test_a_finished_task_still_loses_its_checkpoint(tmp_path):
    """The default must not change: the whole point of clearing it is that a
    done task never resumes."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid = app.store.task_create("goa trip", "plan the goa trip",
                                    origin_msg=1)
        app.store.kv_set(f"task_ckpt_{tid}", json.dumps({"step": 3}))
        app.store.task_finish(tid, "done", "the plan", [])
        assert app.store.kv_get(f"task_ckpt_{tid}") in (None, "", "0"), \
            app.store.kv_get(f"task_ckpt_{tid}")
    finally:
        srv.stop()


def test_a_failed_claim_keeps_the_checkpoint_a_retry_resumes_from(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid = app.store.task_create("goa trip", "plan the goa trip",
                                    origin_msg=1)
        app.store.kv_set(f"task_ckpt_{tid}", json.dumps({"step": 3}))
        app.store.task_finish(tid, "failed", "nothing was made", [],
                              keep_checkpoint=True)
        assert app.store.kv_get(f"task_ckpt_{tid}"), "the checkpoint was lost"
        # and the row really is finished, so nothing resumes it by itself
        assert app.store.task_get(tid)["status"] == "failed"
    finally:
        srv.stop()


def test_the_failed_claim_path_itself_keeps_the_checkpoint(tmp_path):
    """The caller, not just the funnel.

    The two tests above pin store.task_finish's parameter; they stay green if
    the one call site that needs keep_checkpoint stops passing it, which is the
    behaviour this row is about. This drives _verified_result with a claim it
    cannot back and holds both ends: the row ends failed, and the checkpoint a
    retry resumes from is still there (main 12-16)."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid = app.store.task_create("goa trip", "plan the goa trip",
                                    origin_msg=1)
        app.store.kv_set(f"task_ckpt_{tid}", json.dumps({"step": 3}))
        out = app._verified_result({
            "task_id": tid, "ok": True,
            "text": "I wrote plan.pdf and sent it.", "files": []})
        assert out.get("ok") is False, out
        assert app.store.task_get(tid)["status"] == "failed"
        assert app.store.kv_get(f"task_ckpt_{tid}"), (
            "the failed-claim path lost the checkpoint a retry resumes from")
    finally:
        srv.stop()
