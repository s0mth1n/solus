"""The worker asks for the journal mode the app is using.

AN INVARIANT, NOT A FAULT (12-21). This pins a property the two processes
should share; it is not the red-before for a crash. Measured on 12-21: a
`PRAGMA journal_mode=` change is refused with "database is locked" while the
app holds the store, so a mismatch cannot convert the database under a live
app and cannot be the cause of anything. What it can do is leave the two
processes asking for different modes on the same database, which is a defect
in its own right: the worker's mode comes from `wanted_journal_mode()`, whose
first source is `STICK_JOURNAL_MODE` in THAT process's environment, and the
worker's environment is rebuilt by `shellrun.scrub_env()`, whose allowlist
does not carry it.

So: an app launched with STICK_JOURNAL_MODE=DELETE and a worker launched
without it ask for two different modes on one store. The fix is one line -
pass the variable through when it is set - and this test reads the child's
environment as it is handed to the spawn, so it asserts what the child is
actually told rather than what the code meant to tell it.
"""
import stick.agent as A
from test_core import make_app, run


def _app(tmp_path):
    return make_app(tmp_path, {"worker": [{"content": "never reached"}]})


def test_the_worker_is_told_the_journal_mode_the_app_is_using(tmp_path,
                                                             monkeypatch):
    monkeypatch.setenv("STICK_JOURNAL_MODE", "DELETE")
    app, srv = _app(tmp_path)
    tid = app.store.task_create("say hello", "run echo hello")
    seen = {}

    async def fake_exec(*a, **kw):
        seen["env"] = dict(kw.get("env") or {})
        raise FileNotFoundError("the spawn was captured, not made")

    monkeypatch.setattr(A.asyncio, "create_subprocess_exec", fake_exec)

    async def go():
        try:
            await app._worker_subprocess(tid, "say hello", "run echo hello")
        except Exception:       # noqa: BLE001 - the spawn was refused on purpose
            pass

    try:
        run(go())
    finally:
        srv.stop()
    assert seen.get("env"), "the worker was never spawned"
    assert seen["env"].get("STICK_JOURNAL_MODE") == "DELETE", (
        "the worker is not told the journal mode the app is using, so the two "
        "processes ask wanted_journal_mode() for different modes on one store: "
        + str(sorted(k for k in seen["env"] if k.startswith("STICK"))))
