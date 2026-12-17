"""Managing his own schedules from chat (COMPARISON row 41).

Five verbs through the real front door - app.handle() with a scripted
model, so the message path, the tool gate and the answer are the real
ones: list, pause, resume, delete, done. Every answer names the job in his
words, never an id; an ambiguous name asks instead of guessing; a pause and
its resume put back the same fire.

The clock is fake (a settable time.time) so a pause can span minutes and
the resumed fire can be compared exactly, and so "next Thu 08:00" in an
answer is a fixed string.
"""
import asyncio
import time

import pytest

from tests.test_fixes import make_app, run
from solus import tools
from solus.store import Store


class Clock:
    """A settable clock. solus reads time.time() in the store, the tools
    and the agent, so one patch covers all of them; time.monotonic and the
    event loop are untouched."""

    def __init__(self, at: float):
        self.at = at

    def __call__(self) -> float:
        return self.at

    def tick(self, seconds: float) -> None:
        self.at += seconds


@pytest.fixture
def clock(monkeypatch):
    c = Clock(1_800_000_000.0)          # 2027-01-15 08:00 UTC
    monkeypatch.setattr(time, "time", c)
    return c


def _job(app, every=7200, due=None, text="check the water filter"):
    return app.store.schedule_add(every, due if due is not None else
                                  time.time() + 3600, text, creator="owner")


def _tool_output(srv) -> str:
    """What the model was handed after the tool ran: the real output of the
    call that went through the front door."""
    for req in reversed(srv.requests):
        for m in req.get("messages", []):
            if m.get("role") == "tool":
                return str(m.get("content", ""))
    return ""


def _turn(tmp_path, args, text, granted=True, before=None):
    """One chat turn: the model asks for manage_schedule(args), the front
    runs it, and the tool result comes back."""
    # the front answers some of these itself and hands others to a worker
    # (an action-sounding message is a task); both lanes get the same
    # scripted call, so the verb is exercised wherever the front puts it
    step = [{"tool_calls": [("manage_schedule", args)]}, {"content": "ok"}]
    app, srv = make_app(tmp_path, {"front": list(step),
                                   "worker": list(step)})
    asked = []

    async def ask(summary, action_key="", **kw):
        asked.append(summary)
        return granted
    app._ask_request = ask
    if before is not None:
        before(app)

    async def go():
        # one loop for the whole turn: a delegated message runs its worker
        # in the background, and closing the loop would kill it before the
        # tool ever ran
        await app.handle({"text": text, "message_id": 1})
        for _ in range(200):
            if _tool_output(srv):
                break
            await asyncio.sleep(0.05)

    try:
        run(go())
        return _tool_output(srv), app, asked
    finally:
        srv.stop()


def _front_turn(tmp_path, args, granted=True, before=None):
    """The front's own tool call, without the model's routing in the way.

    The front-door tests above go through app.handle(), which is the real
    chat path - but main routes an action-sounding message ("delete the
    water filter one") to a worker, and manage_schedule is deliberately not
    a worker tool (WORKER_TOOLS, and run_tool says so). So the delete cases
    call the tool the way the front calls it: same dispatch, same approval
    path, same answer string, no routing between."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    asked = []

    async def ask(summary, action_key="", **kw):
        asked.append(summary)
        return granted
    app._ask_request = ask
    if before is not None:
        before(app)
    ctx = tools.ToolContext(app.cfg, app.store)
    try:
        out = asyncio.run(tools.run_tool("manage_schedule", args, ctx,
                                         app=app))
    finally:
        srv.stop()
    return out, app, asked


# ---- the five verbs -----------------------------------------------------

def test_list_names_the_jobs_in_his_words(tmp_path, clock):
    def before(app):
        _job(app, 7200, clock.at + 3600, "check the water filter")
        _job(app, None, clock.at + 7200, "send the rent receipt",
             )
    out, app, _ = _turn(tmp_path, {"action": "list"},
                        "what schedules do I have?", before=before)
    assert '"check the water filter"' in out
    assert '"send the rent receipt"' in out
    assert "#" not in out                     # no ids in the answer
    assert "every 120min" in out


def test_pause_keeps_the_fire_it_had(tmp_path, clock):
    holder = {}

    def before(app):
        holder["sid"] = _job(app, 7200, clock.at + 3600)
        holder["due"] = app.store.schedule_get(holder["sid"])["next_due"]
    out, app, asked = _turn(tmp_path, {"action": "pause",
                                       "query": "the water filter one"},
                            "pause the water filter one", before=before)
    assert out.startswith('paused "check the water filter"')
    row = app.store.schedule_get(holder["sid"])
    assert row["active"] == 0 and row["next_due"] == holder["due"]
    assert asked == []                        # a pause needs no approval


def test_resume_puts_back_the_same_fire_not_a_shifted_one(tmp_path, clock):
    holder = {}

    def before(app):
        sid = _job(app, 7200, clock.at + 3600)
        holder["sid"] = sid
        holder["due"] = app.store.schedule_get(sid)["next_due"]
        app.store.schedule_set_active(sid, False)
        clock.tick(1800)                      # half an hour paused
    out, app, asked = _turn(tmp_path, {"action": "resume",
                                       "query": "water filter"},
                            "resume the water filter one", before=before)
    assert out.startswith('resumed "check the water filter"')
    assert "not a shifted one" in out
    row = app.store.schedule_get(holder["sid"])
    assert row["active"] == 1
    assert row["next_due"] == holder["due"]   # exactly the fire it had
    assert len(asked) == 1                    # resume is shown on a card


def test_delete_says_what_it_removed(tmp_path, clock):
    holder = {}

    def before(app):
        holder["sid"] = _job(app, 7200, clock.at + 3600)
    out, app, asked = _front_turn(tmp_path, {"action": "delete",
                                             "query": "the water filter one"},
                                  before=before)
    assert out.startswith('deleted "check the water filter"')
    assert "every 120min" in out and "next" in out   # what it was
    assert "will not fire again" in out
    assert app.store.schedule_get(holder["sid"]) is None
    assert len(asked) == 1


def test_done_ends_it_without_deleting_it(tmp_path, clock):
    holder = {}

    def before(app):
        holder["sid"] = _job(app, None, clock.at + 3600,
                             "take the tablets")
    out, app, _ = _turn(tmp_path, {"action": "done", "query": "tablets"},
                        "mark the tablets one done", before=before)
    assert out.startswith('marked "take the tablets"') and " done;" in out
    assert "still in the list" in out
    row = app.store.schedule_get(holder["sid"])
    assert row is not None and row["active"] == 0
    assert row["last_status"].startswith("done")


def test_a_denied_delete_changes_nothing(tmp_path, clock):
    holder = {}

    def before(app):
        holder["sid"] = _job(app, 7200, clock.at + 3600)
    out, app, _ = _front_turn(tmp_path, {"action": "delete",
                                          "query": "water filter"},
                               granted=False, before=before)
    assert out.startswith("denied")
    assert app.store.schedule_get(holder["sid"]) is not None


# ---- the two ways it must not guess ------------------------------------

def test_an_ambiguous_name_asks_instead_of_guessing(tmp_path, clock):
    def before(app):
        _job(app, None, clock.at + 3600, "morning news digest")
        _job(app, None, clock.at + 7200, "morning stretch")
    out, app, asked = _front_turn(tmp_path, {"action": "delete",
                                             "query": "the morning one"},
                                  before=before)
    assert out.startswith("ambiguous")
    assert '"morning news digest"' in out and '"morning stretch"' in out
    assert "nothing changed" in out
    assert asked == []                        # it never reached a card
    assert len(app.store.schedules_all()) == 2


def test_an_unknown_name_changes_nothing(tmp_path, clock):
    def before(app):
        _job(app, 7200, clock.at + 3600)
    out, app, _ = _turn(tmp_path, {"action": "pause",
                                   "query": "the dentist one"},
                        "pause the dentist one", before=before)
    assert out.startswith("no schedule matches")
    assert app.store.schedules_all()[0]["active"] == 1


# ---- only the five verbs ------------------------------------------------

def test_a_verb_he_did_not_ask_for_is_refused(tmp_path, clock):
    for bad in ("edit", "disable", "enable", "rename", "snooze"):
        out = run(tools.run_tool(
            "manage_schedule", {"action": bad, "query": "water"},
            _ctx(tmp_path)))
        assert out == ("error: action must be list, pause, resume, delete, "
                       "done, move or change")


def test_the_schema_offers_exactly_the_seven_verbs():
    """change joined the list on 12-17: a cadence he asked for is edited in
    place rather than refused with delete-and-recreate, which is the
    half-step that left two jobs running."""
    fn = [t for t in tools.FRONT_TOOLS
          if t["function"]["name"] == "manage_schedule"][0]["function"]
    assert fn["parameters"]["properties"]["action"]["enum"] == [
        "list", "pause", "resume", "delete", "done", "move", "change"]
    assert "query" in fn["parameters"]["properties"]
    assert "when" in fn["parameters"]["properties"]      # the move's time
    assert fn["parameters"]["required"] == ["action"]


def _ctx(tmp_path):
    st = Store(str(tmp_path))
    ctx = tools.ToolContext(_Cfg(), st)
    return ctx


class _Cfg:
    data_dir = "."
    timezone = "UTC"


def test_a_worker_cannot_manage_his_schedules(tmp_path, clock):
    """Main keeps manage_schedule off the worker surface: a job that
    changes his schedules behind his back is not a task, and the refusal
    says so rather than pretending it ran."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    sid = _job(app, 7200, clock.at + 3600)
    before = app.store.schedule_get(sid)["next_due"]
    ctx = tools.ToolContext(app.cfg, app.store)
    ctx.offered = {"set_reminder", "web_search"}      # a worker's catalog
    try:
        out = asyncio.run(tools.run_tool(
            "manage_schedule", {"action": "pause",
                                "query": "water filter"}, ctx, app=app))
    finally:
        srv.stop()
    # refused at whichever gate answers first for a worker: the catalog
    # ("not a tool a worker can use") or the toolset ("disabled for this
    # task"). Both are refusals, and neither runs anything.
    assert out.startswith("error:") and "manage_schedule" in out, out
    assert "nothing ran" in out or "is off" in out, out
    row = app.store.schedule_get(sid)
    assert row["active"] == 1 and row["next_due"] == before


def test_a_worker_with_no_catalog_and_the_schedule_group_still_cannot(tmp_path, clock):
    """The shape the gate found: ctx.offered is None (a worker whose catalog
    build raised), enabled_toolsets includes "schedule" (manage_schedule is
    in that group for the front's benefit), task_id set. Both outer gates
    pass, so the refusal has to be the tool's own - otherwise a worker puts
    a schedule change in front of him as an approval card."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    sid = _job(app, 7200, clock.at + 3600)
    before = app.store.schedule_get(sid)["next_due"]
    asked = []

    async def ask(summary, action_key="", **kw):
        asked.append(summary)
        return True
    app._ask_request = ask
    ctx = tools.ToolContext(app.cfg, app.store)
    ctx.offered = None
    ctx.enabled_toolsets = {"schedule"}
    ctx.task_id = 7
    ctx.is_worker = True
    try:
        out = asyncio.run(tools.run_tool(
            "manage_schedule", {"action": "pause",
                                "query": "water filter"}, ctx, app=app))
    finally:
        srv.stop()
    assert out.startswith("error: manage_schedule is not a tool a worker"), out
    assert asked == [], "a worker reached the approval card"
    row = app.store.schedule_get(sid)
    assert row["active"] == 1 and row["next_due"] == before
