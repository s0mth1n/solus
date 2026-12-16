"""A background task that dies must not die silently.

The rule is ported, not invented: nanobot's feishu runtime and hermes-agent's
cron store notices both retrieve the result in a done callback, return on
cancellation, and report the exception. Ours discarded the task and touched no
result, so the failure surfaced only as a garbage-collection warning on stderr
and he was told nothing (main 12-16).
"""

import asyncio

from test_core import make_app, run


def _trace(app, event):
    try:
        with open(app._log_path, "r", encoding="utf-8") as f:
            return [ln for ln in f if '"' + event + '"' in ln]
    except OSError:
        return []


def _said(app):
    said = []

    async def _capture(line):
        said.append(line)

    app._poll_say = _capture
    return said


def test_a_spawned_task_that_dies_says_one_line(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    said = _said(app)

    async def go():
        async def boom():
            raise RuntimeError("the answer never came back")
        task = app._spawn(boom())
        await asyncio.sleep(0.05)
        assert task.done()
        await asyncio.sleep(0.05)

    try:
        run(go())
    finally:
        srv.stop()
    assert _trace(app, "bg_task_failed"), "the failure was not even traced"
    assert any("never came back" in line for line in said), said


def test_a_task_that_is_cancelled_says_nothing(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    said = _said(app)

    async def go():
        async def wait_forever():
            await asyncio.sleep(30)
        task = app._spawn(wait_forever())
        await asyncio.sleep(0.02)
        task.cancel()
        await asyncio.sleep(0.05)

    try:
        run(go())
    finally:
        srv.stop()
    assert said == [], said
    assert not _trace(app, "bg_task_failed")


def test_one_kind_of_failure_is_not_repeated_in_a_stream(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    said = _said(app)

    async def go():
        async def boom():
            raise RuntimeError("same thing again")
        for _ in range(3):
            app._spawn(boom())
            await asyncio.sleep(0.03)

    try:
        run(go())
    finally:
        srv.stop()
    assert len(said) == 1, said


def test_a_scheduled_job_that_fails_is_said_not_only_traced(tmp_path):
    """Traced and not said is still silent. The weekly backup is the one that
    matters: a failure there leaves a box with no backup and no word about it,
    and the job fires weekly, so one line is not noise (main 12-16)."""
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    said = _said(app)

    async def boom(_job):
        raise OSError("disk full while copying the store")

    async def go():
        await app._job_run({"name": "weekly_backup"}, boom,
                           "job_inflight:weekly_backup")
        await asyncio.sleep(0.05)

    try:
        run(go())
    finally:
        srv.stop()
    assert _trace(app, "job_error"), "the job failure was not traced"
    assert any("weekly backup" in line.lower() and "disk full" in line
               for line in said), said
    # the in-flight flag is still cleared, or the job never runs again
    assert app.store.kv_get("job_inflight:weekly_backup") == ""
