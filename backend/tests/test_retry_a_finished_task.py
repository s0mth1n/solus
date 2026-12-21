"""Retrying a task that finished (row 35, w1).

A task that came back done or partial is the one a person most often wants
again - the answer was thin, or the box moved under it. The retry path
refused anything that was not failed, cancelled or interrupted, so the
button did nothing and said the task was not retryable.

The test is about the run, not the flag: after the retry the worker must
actually start again and a second report must reach him.
"""
import asyncio

from test_core import make_app, run


def _script():
    return {"front": [
        {"tool_calls": [("delegate_task", {"title": "disk check",
                                           "brief": "how much disk is free"})]},
        {"content": "On it."},
        {"content": "Ran it again."}],
        "worker": [{"content": "About 42G of disk is free."}]}


def _finished(app):
    """The row says finished AND the worker's own task is done.

    TWO SOURCES OF TRUTH, AND THE TEST READ THE ONE THAT SETTLES FIRST (#481).
    The worker writes the row before its asyncio task returns, and
    `subagent_retry` refuses a task whose worker task is still running - so a
    test that watched only the row pressed retry into the gap between the two
    and got "task 1 is still running" back as if it were the product's answer.
    The gap is a scheduling gap: invisible on an idle box, wide enough to lose
    under a loaded one (run 50761652385, head 964758ce, 0.87s into the test;
    the same test passes alone in 1.24s). Wait on the state the retry path
    itself reads.
    """
    t = app.store.tasks()
    if not t or t[0]["status"] == "running":
        return False
    w = app.workers.get(t[0]["id"])
    return w is None or w.done()


def test_a_finished_task_can_be_retried_and_reports_again(tmp_path):
    app, srv = make_app(str(tmp_path), _script())
    app.cfg.quiet_start = app.cfg.quiet_end = 0
    replies = []
    orig = app.tg.send

    async def send(text, reply_to=None, buttons=None):
        replies.append(text)
        return await orig(text, reply_to=reply_to, buttons=buttons)
    app.tg.send = send

    async def go():
        d = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "how much disk is free",
                              "message_id": 1})
            for _ in range(200):
                if _finished(app):
                    break
                await asyncio.sleep(0.05)
            assert app.store.tasks()[0]["status"] == "done", app.store.tasks()
            before = len([r for r in replies if "42" in r])
            got = app.subagent_retry(app.store.tasks()[0]["id"])
            assert got.get("ok") is True, got
            for _ in range(200):
                if _finished(app) and len([r for r in replies
                                           if "42" in r]) > before:
                    break
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.3)
            after = len([r for r in replies if "42" in r])
            assert after > before, replies   # it ran again and reported again
        finally:
            d.cancel()
    run(asyncio.wait_for(go(), 90))
    srv.stop()
