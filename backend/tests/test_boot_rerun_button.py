"""The boot line's rerun button: one tap, and only on what it named.

The boot notice says "Say the word and I'll rerun it". The button is that
word, with him deciding - the alternative (Hermes' auto-resume) re-runs
whatever was running when the host killed it, which on a phone-class box is
often the thing that caused the kill.

Two conditions it must keep: it reruns the specific thing the line named,
never "the last thing"; and it does not survive a restart. The three cases
below are the reason our design cannot loop: twice, while running, after it
finished.
"""
import asyncio

from test_core import make_app


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=60))


def _record_buttons(app):
    """FakeTG.send takes buttons and does not keep them; keep them here."""
    seen = []
    orig = app.tg.send

    async def send(text, reply_to=None, buttons=None, chat_id=None):
        if buttons:
            seen.append(list(buttons))
        return await orig(text, reply_to=reply_to, buttons=buttons,
                          chat_id=chat_id)
    app.tg.send = send
    return seen


def _boot(app):
    _run(app._boot_recovery())


def _press(app, boot_id, task_id):
    _run(app._callback({"callback_id": "cb1",
                        "data": f"rr:{boot_id}:{task_id}",
                        "message_id": 77}))


def _texts(app):
    return " ".join(t for k, t in app.tg.sent if k == "text")


def test_the_boot_line_carries_a_rerun_button_for_what_it_named(tmp_path):
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("find a walnut dining set", "under 40k")
    buttons = _record_buttons(app)
    _boot(app)
    assert buttons, [t for k, t in app.tg.sent]
    (row,) = buttons[0]
    label, data = row
    assert data == f"rr:{app._boot_id}:{tid}", data
    assert "walnut dining set" in label, label
    srv.stop()


def test_no_button_when_nothing_was_cut_off(tmp_path):
    app, srv = make_app(tmp_path, [])
    buttons = _record_buttons(app)
    _boot(app)
    assert buttons == [], buttons
    srv.stop()


def test_a_task_that_resumed_itself_gets_no_button(tmp_path):
    """A checkpointed task is already picked up at boot; a button for it
    would rerun something that is running."""
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("long job", "brief")
    app.store.kv_set(f"task_ckpt_{tid}", '{"msgs": []}')
    buttons = _record_buttons(app)
    _boot(app)
    assert all(not d.endswith(f":{tid}") for row in buttons for _l, d in row), \
        buttons
    srv.stop()


def test_the_button_reruns_that_task(tmp_path):
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("find a walnut dining set", "under 40k")
    other = app.store.task_create("unrelated", "other brief")
    _boot(app)

    async def go():
        await app._callback({"callback_id": "cb1",
                             "data": f"rr:{app._boot_id}:{tid}",
                             "message_id": 77})
        for _ in range(200):
            if app.store.task_get(tid)["status"] == "running":
                break
            await asyncio.sleep(0.02)
    _run(go())
    assert app.store.task_get(tid)["status"] == "running"
    assert app.store.task_get(other)["status"] == "interrupted"
    assert tid in app.workers
    srv.stop()


def test_pressing_twice_starts_one_copy(tmp_path):
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("find a walnut dining set", "under 40k")
    _boot(app)
    _press(app, app._boot_id, tid)
    _press(app, app._boot_id, tid)
    assert list(app.workers) == [tid], app.workers
    # one start, not two: the second press is answered, and only one
    # "Rerunning ... now." reaches him (the workers dict is keyed by task id,
    # so it would show one entry even if the task were started twice)
    assert _texts(app).count('Rerunning "') == 1, _texts(app)
    assert "already running" in _texts(app), _texts(app)
    srv.stop()


def test_pressing_while_it_is_running_starts_nothing(tmp_path):
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("find a walnut dining set", "under 40k")
    _boot(app)
    app.store.db.execute("UPDATE tasks SET status='running' WHERE id=?",
                         (tid,))
    app.store.db.commit()
    _press(app, app._boot_id, tid)
    assert tid not in app.workers, app.workers
    assert "already running" in _texts(app), _texts(app)
    srv.stop()


def test_pressing_after_it_finished_does_nothing(tmp_path):
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("find a walnut dining set", "under 40k")
    _boot(app)
    app.store.task_finish(tid, "done", "all set", [])
    _press(app, app._boot_id, tid)
    assert tid not in app.workers, app.workers
    assert "already finished" in _texts(app), _texts(app)
    srv.stop()


def test_a_button_from_an_earlier_boot_does_nothing(tmp_path):
    """A stale button that reruns something from three boots ago is a trap,
    so the button names the boot it was sent in and only that boot's press
    counts."""
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("find a walnut dining set", "under 40k")
    _boot(app)
    old = app._boot_id
    app._boot_id = "deadbeef"          # the next process start
    _press(app, old, tid)
    assert tid not in app.workers, app.workers
    assert "earlier restart" in _texts(app), _texts(app)
    srv.stop()
