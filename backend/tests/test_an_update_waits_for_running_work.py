"""Row 141: an update waits for running work before it restarts the box.

The upgrade ends in a restart, and the restart ends whatever is running. He
said yes to the upgrade; he did not say yes to losing the job. So `/update now`
holds while a task is running, says what it is waiting for, and past the cap
asks instead of cutting the task off.

The three tests here drive the real command handler with the approval stubbed,
and the wait shortened to one poll: the point is the order (wait, then run) and
the words he is given, not the clock.
"""
import pytest

from solus import agent as agent_mod
from tests.test_core import run
from tests.test_update_card import _app, _install


def _running(app, title="checking flights"):
    tid = app.store.task_create(title, "brief")
    app.store.db.execute("UPDATE tasks SET status='running' WHERE id=?",
                         [tid])
    app.store.db.commit()
    return tid


def _fast(monkeypatch, cap=10.0):
    monkeypatch.setattr(agent_mod, "_UPDATE_WAIT_POLL", 0.01, raising=False)
    monkeypatch.setattr(agent_mod, "_UPDATE_WAIT_CAP", cap, raising=False)


def test_the_update_waits_for_a_running_task_before_it_restarts(tmp_path,
                                                               monkeypatch):
    marker = tmp_path / "ran.txt"
    prefix = _install(tmp_path, marker)
    app, said, asked = _app(tmp_path, monkeypatch, prefix)
    app._approve_answer = True
    _running(app)
    real = app.store.running_tasks
    looks = {"n": 0}

    def finishing():
        # the job finishes while the update is waiting
        looks["n"] += 1
        return real() if looks["n"] == 1 else []
    app.store.running_tasks = finishing
    _fast(monkeypatch)
    assert run(app._command("/update now", {"message_id": 11})) is True
    assert any("Waiting for" in s and "checking flights" in s for s in said)
    assert marker.read_text().strip() == "--upgrade"     # and then it ran
    assert len(asked) == 1                              # only the first card


def test_past_the_cap_it_asks_rather_than_cutting_the_task_off(tmp_path,
                                                             monkeypatch):
    marker = tmp_path / "ran.txt"
    prefix = _install(tmp_path, marker)
    app, said, asked = _app(tmp_path, monkeypatch, prefix)
    answers = [True, False]          # yes to the update, no to cutting it off

    async def ask(task_id, command, action_key="", **k):
        asked.append({"command": command, "key": action_key})
        return answers.pop(0)
    app._ask_approval = ask
    _running(app, "a long job")
    _fast(monkeypatch, cap=0.03)
    assert run(app._command("/update now", {"message_id": 12})) is True
    assert len(asked) == 2
    assert "still running" in asked[1]["command"]
    assert "a long job" in asked[1]["command"]
    # a card he can clear is not a rule he can keep: no standing key
    assert asked[1]["key"] == ""
    assert not marker.exists()                          # nothing ran
    assert any("Not updating" in s and "a long job" in s for s in said)


def test_past_the_cap_and_he_says_go_it_updates(tmp_path, monkeypatch):
    marker = tmp_path / "ran.txt"
    prefix = _install(tmp_path, marker)
    app, said, asked = _app(tmp_path, monkeypatch, prefix)
    app._approve_answer = True
    _running(app, "a long job")
    _fast(monkeypatch, cap=0.03)
    assert run(app._command("/update now", {"message_id": 13})) is True
    assert len(asked) == 2
    assert marker.read_text().strip() == "--upgrade"
    assert any("Updating" in s for s in said)


def test_no_running_work_means_no_waiting_and_one_card(tmp_path, monkeypatch):
    marker = tmp_path / "ran.txt"
    prefix = _install(tmp_path, marker)
    app, said, asked = _app(tmp_path, monkeypatch, prefix)
    app._approve_answer = True
    _fast(monkeypatch)
    assert run(app._command("/update now", {"message_id": 14})) is True
    assert not any("Waiting for" in s for s in said)
    assert len(asked) == 1
    assert marker.read_text().strip() == "--upgrade"


def test_the_wait_hands_the_handle_lock_back_while_it_polls(tmp_path,
                                                            monkeypatch):
    """Main 12-19: the wait held the handle lock for up to ten minutes, and
    messages are handled in arrival order behind it - so "update now" plus one
    ordinary question was ten silent minutes, the hang the feature exists to
    prevent. The lock is handed back for each poll and taken again after.

    The turn is simulated the way a real one runs: the handle lock is taken and
    the _LOCK_HELD cell is set, because that cell is what tells the release
    path (and _safe_handle's finally) who owns the lock."""
    import asyncio as _asyncio

    marker = tmp_path / "ran.txt"
    prefix = _install(tmp_path, marker)
    app, said, asked = _app(tmp_path, monkeypatch, prefix)
    app._approve_answer = True
    _running(app, "a long job")
    real = app.store.running_tasks
    looks = {"n": 0}

    def finishing():
        looks["n"] += 1
        return real() if looks["n"] == 1 else []
    app.store.running_tasks = finishing
    _fast(monkeypatch, cap=10.0)
    seen = []
    real_sleep = _asyncio.sleep

    async def spy(d):
        seen.append(app._handle_lock.locked())
        await real_sleep(d)
    monkeypatch.setattr(agent_mod.asyncio, "sleep", spy)

    async def drive():
        await app._handle_lock.acquire()
        tok = agent_mod._LOCK_HELD.set({"held": True})
        try:
            return await app._command("/update now", {"message_id": 15})
        finally:
            agent_mod._LOCK_HELD.reset(tok)
            if app._handle_lock.locked():
                app._handle_lock.release()

    assert run(drive()) is True
    assert seen, "the wait never slept, so nothing was measured"
    assert not any(seen), "the handle lock was still held during a poll"
    assert marker.read_text().strip() == "--upgrade"     # and it still ran


def test_a_second_update_during_the_wait_does_not_start_a_second_run(
        tmp_path, monkeypatch):
    """Main 12-20, on the lock hand-back: the wait releases the handle lock so
    the next message gets through, and "/update now" is a message. So a second
    ask lands inside the first one's wait - and without a marker it would start
    a second run: two pulls, two installs, two restarts, where the window it
    replaced was milliseconds.

    The second ask is sent from inside the first poll, which is where a real
    one arrives now that the lock is handed back.
    """
    import asyncio as _asyncio

    from solus import update as update_mod

    marker = tmp_path / "ran.txt"
    prefix = _install(tmp_path, marker)
    app, said, asked = _app(tmp_path, monkeypatch, prefix)
    app._approve_answer = True
    _running(app, "a long job")
    _fast(monkeypatch, cap=10.0)

    runs = []
    monkeypatch.setattr(update_mod, "run",
                        lambda: runs.append(1) or {"ok": True, "said": "done"},
                        raising=False)
    monkeypatch.setattr(update_mod, "summary", lambda r: "Updated.",
                        raising=False)

    real = app.store.running_tasks
    looks = {"n": 0}

    def finishing():
        looks["n"] += 1
        return real() if looks["n"] < 4 else []
    app.store.running_tasks = finishing

    real_sleep = _asyncio.sleep
    fired = {"done": False}

    async def spy(d):
        if not fired["done"]:
            fired["done"] = True
            # the message that gets through because the lock was handed back
            await app._command("/update now", {"message_id": 22})
        await real_sleep(d)
    monkeypatch.setattr(agent_mod.asyncio, "sleep", spy)

    assert run(app._command("/update now", {"message_id": 21})) is True
    assert fired["done"] is True            # the second ask did land mid-wait
    assert len(runs) == 1                   # and it started nothing
    assert any("already waiting" in s for s in said)
