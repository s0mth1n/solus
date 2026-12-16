"""A turn that carries a front-only tool does not delegate.

A worker is never offered set_reminder, schedule_task, manage_schedule,
list_schedules, or the phone, google and mcp tools. So a turn that
delegates an ask only one of them can serve ends with the worker's "not a
tool a worker can use: nothing ran" and the model's own claim on top of it:
he asked for a reminder and heard "that reminder change did not go through",
he asked for a recurring job and heard "Scheduled. (Part of this
unfinished.)".

The rule is structural: whatever put a front-only tool on this turn's list
also takes delegation off it. tools.FRONT_ONLY is computed from the two
tool lists, so a tool added to the front and not to the worker joins it the
moment it is defined.
"""
import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from solus import tools  # noqa: E402
from test_core import make_app  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 17, 9, 5, tzinfo=IST)

#: every front-only tool, pinned. Adding one is a decision about delegation,
#: not an accident: a tool only the front can run is a turn that must not
#: hand its ask to a worker. Update this list when you add one, and say in
#: the commit which turn shape needs it.
#:
#: need_access came OFF this list on 12-17: it is declared WORKER_ONLY, so a
#: worker must be able to call it and it must not be handed back to the
#: front. It is still in FRONT_TOOLS so the front can record the same
#: declaration, and it now has an impl for that path.
FRONT_ONLY_TODAY = {
    "group_state", "group_memory", "group_digest", "send_person", "person",
    "delegate_task", "delegate_group", "task_status", "list_tasks",
    "stop_task", "note_task", "commitment", "constraint",
    "memory_file", "recall_why", "memory_age", "memory_refresh",
    "memory_export", "memory_timeline", "forget", "set_reminder", "speak",
    "history_search", "schedule_task", "recipe_save", "recipe_run",
    "recipe_list", "skills_admin", "agent_settings", "messaging_admin",
    "service_set", "project_score", "list_schedules", "set_setting",
    "manage_schedule", "watch", "watch_stop", "memory_update",
    "use_toolsets", "weather", "convert", "date_math",
    # memory_list and memory_pin (12-17): he asks to see what is remembered,
    # to keep a fact for good, or to let one expire again. That is a front
    # turn by its shape - a direct request about what I hold about him, asked
    # and answered in the same breath - not work handed to a worker, and the
    # pin is about his own memory rather than a task's.
    "memory_list", "memory_pin",
}


def test_the_front_only_set_is_computed_and_pinned():
    assert set(tools.FRONT_ONLY) == FRONT_ONLY_TODAY, (
        "the front-only tool set changed: "
        f"added {sorted(set(tools.FRONT_ONLY) - FRONT_ONLY_TODAY)}, "
        f"gone {sorted(FRONT_ONLY_TODAY - set(tools.FRONT_ONLY))}. "
        "A front-only tool is a turn that must not delegate - say which "
        "turn shape needs it before adding it here.")


def _offered(tmp_path, text, cfg=None):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}], "worker": []})
    app.cfg.timezone = "Asia/Calcutta"
    app._local_now = lambda ts=None: NOW
    for k, v in (cfg or {}).items():
        setattr(app.cfg, k, v)
    if getattr(app.cfg, "phone_enabled", False) and not hasattr(app, "phone"):
        app.phone = object()      # the adapter is what offers phone_*

    async def say(t, reply_to=None, **kw):
        return True
    app._say = say

    async def go():
        await app.handle({"text": text, "message_id": 1})
        for _ in range(40):
            await asyncio.sleep(0.02)
    try:
        asyncio.run(go())
    finally:
        srv.stop()
    names = set()
    for r in srv.requests:
        for t in (r.get("tools") or []):
            fn = (t or {}).get("function") or {}
            if fn.get("name"):
                names.add(fn["name"])
    return names


def test_a_schedule_ask_without_the_word_reminder_does_not_delegate(tmp_path):
    """The gate's shape: schedule wording, no reminder cue."""
    names = _offered(
        tmp_path, "add a recurring task to check the box every day at 12:30")
    assert "schedule_task" in names, names
    assert "delegate_task" not in names, names


def test_every_morning_summarise_does_not_delegate(tmp_path):
    names = _offered(
        tmp_path, "every morning at 9 summarise my calendar and email it to me")
    assert "delegate_task" not in names, names


def test_a_reminder_ask_does_not_delegate(tmp_path):
    names = _offered(
        tmp_path, "set a daily reminder at 12:30 am to check the box")
    assert "set_reminder" in names, names
    assert "delegate_task" not in names, names


def test_a_phone_ask_does_not_delegate(tmp_path):
    names = _offered(tmp_path, "send a text to Suresh that I am running late",
                     {"phone_enabled": True})
    assert "delegate_task" not in names, names


def test_a_plain_work_ask_still_delegates(tmp_path):
    names = _offered(
        tmp_path, "research three standing desks and compare them")
    assert "delegate_task" in names, names
