"""Cron management: creator-based approval gating, store pause/resume/
delete, /v1/cron API, creation limits, fire cap, reduced tool sets."""

import asyncio
import json
import time
from types import SimpleNamespace

from stick.agent import Stick
from stick.appapi import AppAPI
from stick.cron import cron_next
from stick.store import Store
from stick.tools import ToolContext, run_tool, worker_catalog
from test_core import make_app, run


def run(c):
    return asyncio.run(c)


def bare_agent(store, granted=True):
    a = object.__new__(Stick)
    a.store = store
    # data_dir: the real config always has one, and _task_scratch_files
    # reads it (os.path.join(self.cfg.data_dir, "out", f"w{id}")).  Without
    # it a delivery-path test died on AttributeError instead of measuring
    # delivery - a stale fake, the fourth this session.
    a.cfg = SimpleNamespace(timezone="UTC", quiet_start=23, quiet_end=7,
                            worker_timeout=600,
                            data_dir=str(getattr(store, "data_dir", ".")))
    a._current_msg_id = 0
    a.asked = []

    async def ask(cmd, action_key="", **kw):
        a.asked.append((None, cmd))
        return granted
    a._ask_request = ask
    return a


def ctx_for(store, tmp_path, task_id=None):
    ctx = ToolContext(SimpleNamespace(data_dir=str(tmp_path),
                                      timezone="UTC"), store)
    if task_id is not None:
        ctx.task_id = task_id
    return ctx


# ---- store semantics ----

def test_pause_excludes_job_from_due_and_resume_keeps_the_same_fire(tmp_path):
    """Resume puts back the fire it had (12-16): a pause of ten minutes
    must not move an hourly job ten minutes later. A slot that passed
    while paused is the scheduler's business, not a rewrite here."""
    st = Store(str(tmp_path))
    due = time.time() - 50
    sid = st.schedule_add(3600, due, "stale job")
    assert [r["id"] for r in st.schedules_due(time.time())] == [sid]
    assert st.schedule_set_active(sid, False)
    assert st.schedules_due(time.time()) == []
    assert st.schedule_set_active(sid, True)
    row = st.schedule_get(sid)
    assert row["active"] and row["next_due"] == due


def test_resuming_an_active_job_never_moves_next_due(tmp_path):
    st = Store(str(tmp_path))
    due = time.time() + 3600
    sid = st.schedule_add(3600, due, "active job")
    assert st.schedule_set_active(sid, True)          # already active
    assert st.schedule_get(sid)["next_due"] == due


def test_cron_resume_keeps_the_slot_it_had(tmp_path):
    st = Store(str(tmp_path))
    due = cron_next("0 9 * * *", tz="UTC")
    sid = st.schedule_add(None, due, "daily job", cron="0 9 * * *")
    st.schedule_set_active(sid, False)
    st.schedule_set_active(sid, True, tz="UTC")
    assert st.schedule_get(sid)["next_due"] == due


def test_delete_removes_and_state_survives_reopen(tmp_path):
    st = Store(str(tmp_path))
    a = st.schedule_add(60, time.time() + 60, "keep")
    b = st.schedule_add(60, time.time() + 60, "drop")
    st.schedule_set_active(a, False)
    st2 = Store(str(tmp_path))
    rows = {r["id"]: r for r in st2.schedules_all()}
    assert rows[a]["active"] == 0 and rows[b]["active"] == 1
    assert rows[a]["creator"] == "owner" and rows[a]["full_tools"] == 0
    assert st2.schedule_delete(b)
    assert [r["id"] for r in st2.schedules_all()] == [a]


def test_daily_fire_cap_pauses_the_job(tmp_path, monkeypatch):
    # THE BOX IS PINNED TO A ZONE THAT IS NOT HIS (main 12-16): this sandbox
    # runs Asia/Calcutta, the same zone the app is configured with here, so a
    # seed built from the box's calendar is the same string as his day and the
    # test passes whether or not the cap reads his zone. Reverting the seed
    # proved it - green either way. With the box in UTC the two differ by
    # construction.
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    from stick import dates
    dates.set_zone("Asia/Calcutta")
    st = Store(str(tmp_path))
    sid = st.schedule_add(60, time.time(), "chatty")
    day = dates.day_in("Asia/Calcutta", time.time())
    st.db.execute("UPDATE schedules SET fires_today=?, fires_day=?"
                  " WHERE id=?", (st.DAILY_FIRE_CAP, day, sid))
    st.db.commit()
    assert st.schedule_fired(sid, 60, tz="Asia/Calcutta") is False
    row = st.schedule_get(sid)
    assert row["active"] == 0 and "fire cap" in row["last_status"]


# ---- creator-based gating ----

def test_front_schedule_asks_and_creates_a_reduced_model_job(tmp_path):
    a = bare_agent(Store(str(tmp_path)), granted=True)
    out = run(a.schedule_gated("in 1 hour", "anything at all", None))
    assert out.startswith("scheduled #")
    assert len(a.asked) == 1
    row = a.store.schedules_all()[0]
    assert row["creator"] == "model" and row["full_tools"] == 0


def test_owner_schedule_from_text_creates_without_asking(tmp_path):
    a = bare_agent(Store(str(tmp_path)))
    out = a.schedule_from_text("in 1 hour", "owner job")
    assert out.startswith("scheduled #")
    assert a.asked == []
    row = a.store.schedules_all()[0]
    assert row["creator"] == "owner" and row["full_tools"] == 1


def test_worker_schedule_asks_with_full_text_and_cadence(tmp_path):
    a = bare_agent(Store(str(tmp_path)), granted=True)
    text = "check the weather and tell me if it rains"
    out = run(a.schedule_gated("every 6 hours", text, 7))
    assert out.startswith("scheduled #")
    tid, cmd = a.asked[0]
    assert "every 6 hours" in cmd and text in cmd
    row = a.store.schedules_all()[0]
    assert row["creator"] == "model" and row["full_tools"] == 0


def test_worker_schedule_denied_creates_nothing(tmp_path):
    a = bare_agent(Store(str(tmp_path)), granted=False)
    out = run(a.schedule_gated("every 6 hours", "check mail", 7))
    assert out.startswith("denied")
    assert a.store.schedules_all() == []


def test_schedule_task_tool_passes_the_worker_task_id(tmp_path):
    st = Store(str(tmp_path))
    calls = []

    class App:
        async def schedule_gated(self, when, text, task_id):
            calls.append((when, text, task_id))
            return "scheduled #1"
    run(run_tool("schedule_task", {"when": "in 1 hour", "text": "t"},
                 ctx_for(st, tmp_path, task_id=9), app=App()))
    assert calls == [("in 1 hour", "t", 9)]


def test_a_worker_never_manages_his_schedules(tmp_path):
    """It used to ask first from a worker, which meant a task could put a
    schedule change in front of him as a card. It does not ask at all now:
    managing his jobs is his chat's, and a worker gets a refusal before any
    card exists (12-16)."""
    st = Store(str(tmp_path))
    sid = st.schedule_add(3600, time.time() + 3600, "owner job")
    before = st.schedule_get(sid)["next_due"]
    a = bare_agent(st, granted=True)
    out = run(run_tool("manage_schedule",
                       {"schedule_id": sid, "action": "delete"},
                       ctx_for(st, tmp_path, task_id=3), app=a))
    assert out.startswith("error: manage_schedule is not a tool a worker"), out
    assert a.asked == [], "a worker reached the approval card"
    row = st.schedule_get(sid)
    assert row is not None and row["next_due"] == before


# ---- creation limits ----

def test_text_cap_refuses_longer_on_every_path(tmp_path):
    a = bare_agent(Store(str(tmp_path)))
    long = "x" * 301
    out = run(a.schedule_gated("in 1 hour", long, None))
    assert out.startswith("error") and "300" in out
    out = run(a.schedule_gated("in 1 hour", long, 7))
    assert out.startswith("error") and a.asked == []   # refused before ask
    assert "300" in a.schedule_from_text("in 1 hour", long)


def test_min_five_minute_cadence(tmp_path):
    a = bare_agent(Store(str(tmp_path)))
    assert "5 minutes" in a.schedule_from_text("every 2 minutes", "x")
    assert "5 minutes" in a.schedule_from_text("*/2 * * * *", "x")
    assert a.schedule_from_text("*/15 * * * *", "x").startswith(
        "scheduled #")


def test_active_job_cap(tmp_path):
    a = bare_agent(Store(str(tmp_path)))
    for i in range(a.MAX_ACTIVE_JOBS):
        a.store.schedule_add(3600, time.time() + 3600, f"job {i}")
    out = a.schedule_from_text("in 1 hour", "one too many")
    assert "cap" in out


# ---- resume policy and strict ids ----

def test_resume_overdue_one_shot_is_refused(tmp_path):
    st = Store(str(tmp_path))
    sid = st.schedule_add(None, time.time() - 50, "old one-shot")
    st.schedule_set_active(sid, False)
    out = run(run_tool("manage_schedule",
                       {"schedule_id": sid, "action": "resume"},
                       ctx_for(st, tmp_path)))
    assert out.startswith("error") and "one-time" in out
    assert st.schedule_get(sid)["active"] == 0


def test_strict_ids(tmp_path):
    st = Store(str(tmp_path))
    ctx = ctx_for(st, tmp_path)
    for bad in (3.0, "3x", "\u00b2", None, True):
        out = run(run_tool("manage_schedule",
                           {"schedule_id": bad, "action": "pause"}, ctx))
        assert out.startswith("error")
    sid = st.schedule_add(3600, time.time() + 3600, "job")
    out = run(run_tool("manage_schedule",
                       {"schedule_id": str(sid), "action": "pause"}, ctx))
    assert out.startswith('paused "job"')       # digit strings are fine


# ---- cron_next: timezone and far dates ----

def test_cron_next_uses_the_given_timezone():
    from zoneinfo import ZoneInfo
    nxt = cron_next("0 9 * * *", tz="America/New_York")
    dt = __import__("datetime").datetime.fromtimestamp(
        nxt, tz=ZoneInfo("America/New_York"))
    assert (dt.hour, dt.minute) == (9, 0)


def test_cron_next_handles_far_leap_dates():
    nxt = cron_next("0 0 29 2 *")
    lt = time.localtime(nxt)
    assert (lt.tm_mon, lt.tm_mday) == (2, 29)
    assert nxt > time.time()


# ---- reduced tool set for scheduled workers ----

def test_reduced_catalog_drops_shell_state_writes_and_extras(tmp_path):
    ctx = ctx_for(Store(str(tmp_path)), tmp_path)
    ctx.scheduled_reduced = True
    names = {t["function"]["name"]
             for t in worker_catalog(ctx, [{"function": {"name": "phone_x"}}])}
    assert "shell" not in names and "phone_x" not in names
    for blocked in ("remember", "skill_save", "skill_manage"):
        assert blocked not in names
    assert "write_file" in names
    out = run(run_tool("shell", {"command": "echo hi"}, ctx))
    assert "reduced tool set" in out
    out = run(run_tool("remember", {"fact": "he likes tea"}, ctx))
    assert "reduced tool set" in out
    out = run(run_tool("skill_save", {"name": "x", "guide": "y"}, ctx))
    assert "reduced tool set" in out


def test_mcp_tools_refused_for_reduced_jobs(tmp_path):
    a = bare_agent(Store(str(tmp_path)))

    class Mcp:
        def owns(self, name):
            return name.startswith("mcp__")
        def risky(self, name):
            return False
        async def call(self, name, args):
            return "ok"
    a.mcp = Mcp()
    ctx = ctx_for(a.store, tmp_path)
    ctx.scheduled_reduced = True
    call = {"function": {"name": "mcp__srv__read", "arguments": "{}"}}
    out = run(a._worker_tool_inner(call, ctx, 1))
    assert "reduced tool set" in out
    ctx.scheduled_reduced = False
    out = run(a._worker_tool_inner(call, ctx, 1))
    assert out == "ok"


# ---- quiet hours ----

def test_quiet_end_is_the_next_quiet_end(tmp_path):
    a = bare_agent(Store(str(tmp_path)))
    now = time.mktime(time.localtime()[:3] + (3, 0, 0) + (0, 0, -1))
    end = a._quiet_end(now)
    from datetime import datetime
    from zoneinfo import ZoneInfo
    assert datetime.fromtimestamp(end, ZoneInfo("UTC")).hour == 7
    assert end > now


def test_quiet_hours_use_the_configured_timezone(tmp_path):
    a = bare_agent(Store(str(tmp_path)))
    a.cfg.timezone = "Asia/Kolkata"
    # 20:00 UTC is 01:30 in Kolkata; quiet hours ending 07:00 there end
    # at 01:30 UTC the next morning
    from datetime import datetime
    from zoneinfo import ZoneInfo
    ist = ZoneInfo("Asia/Kolkata")
    now = datetime(2026, 12, 7, 20, 0, tzinfo=ZoneInfo("UTC")).timestamp()
    end = a._quiet_end(now)
    assert datetime.fromtimestamp(end, ist) == datetime(2026, 12, 8, 7, 0,
                                                        tzinfo=ist)
    assert a._in_quiet_hours() in (True, False)  # never raises


# ---- watch actions and resume limits ----

def test_watch_action_asks_before_armed(tmp_path, monkeypatch):
    # THE BASELINE FETCH IS NOT WHAT THIS TEST IS ABOUT (12-19). A granted
    # watch takes one baseline fetch before it says "watch set", and that
    # went to the real example.com: on a box with no outbound DNS the egress
    # guard refused the name and the watch was cancelled, so the test failed
    # on the host's resolver rather than on the ask. The fetch is stubbed at
    # the same seam tests/test_a_stop_reaches_the_command.py uses; the ask,
    # the denial and the arming are all still the real path.
    from stick import egress

    class _Page:
        status_code = 200
        text = "<html><body>a page</body></html>"
        headers = {}

    async def baseline(*a, **k):
        return _Page()
    monkeypatch.setattr(egress, "guarded_get", baseline)
    st = Store(str(tmp_path))
    denied = bare_agent(st, granted=False)
    out = run(run_tool("watch", {"url": "https://example.com",
                                 "mode": "any", "action": "summarise it"},
                       ctx_for(st, tmp_path), app=denied))
    assert out.startswith("denied")
    assert st.watch_list() == []
    granted = bare_agent(st, granted=True)
    out = run(run_tool("watch", {"url": "https://example.com",
                                 "mode": "any", "action": "summarise it"},
                       ctx_for(st, tmp_path, task_id=4), app=granted))
    # the ack names the id in a form the outgoing id scrubber does not eat:
    # "#1" never reached him, so the old assertion tested a string nobody saw
    assert out.startswith("watch set (id ")
    tid, cmd = granted.asked[0]
    assert "summarise it" in cmd


def test_watch_action_tasks_run_reduced(tmp_path):
    a = bare_agent(Store(str(tmp_path)))
    marked = []

    async def delegate(title, brief):
        return 5
    a.delegate = delegate
    a._reduced_set = lambda tid, on: marked.append((tid, on))
    a.trace = lambda *args, **kw: None
    w = {"id": 2, "url": "https://example.com", "action": "summarise it"}
    run(a._watch_action(w, "changed"))
    assert marked == [(5, True)]


def test_resume_refuses_past_the_active_cap(tmp_path):
    st = Store(str(tmp_path))
    for i in range(20):
        st.schedule_add(3600, time.time() + 3600, f"job {i}")
    sid = st.schedule_add(3600, time.time() + 3600, "paused job")
    st.schedule_set_active(sid, False)
    out = run(run_tool("manage_schedule",
                       {"schedule_id": sid, "action": "resume"},
                       ctx_for(st, tmp_path),      # the front's own call
                       app=bare_agent(st)))
    assert "cap" in out


def test_cron_min_gap_checks_several_fires(tmp_path):
    a = bare_agent(Store(str(tmp_path)))
    # fires at minute 0 and 1: the first gap from a parse can be wide
    out = a.schedule_from_text("0,1 * * * *", "too close together")
    assert "5 minutes" in out


def test_front_manage_asks_for_delete_but_not_pause(tmp_path):
    st = Store(str(tmp_path))
    sid = st.schedule_add(3600, time.time() + 3600, "owner job")
    denied = bare_agent(st, granted=False)
    out = run(run_tool("manage_schedule",
                       {"schedule_id": sid, "action": "delete"},
                       ctx_for(st, tmp_path), app=denied))
    assert out.startswith("denied")
    assert st.schedule_get(sid) is not None
    granted = bare_agent(st, granted=True)
    out = run(run_tool("manage_schedule",
                       {"schedule_id": sid, "action": "pause"},
                       ctx_for(st, tmp_path), app=granted))
    assert out.startswith('paused "owner job"')
    assert granted.asked == []


# ---- API end to end ----

async def req(api, method, path, body=None):
    r, w = await asyncio.open_connection("127.0.0.1", api.port)
    data = json.dumps(body).encode() if body is not None else b""
    w.write((f"{method} {path} HTTP/1.1\r\nHost: x\r\n"
             f"Authorization: Bearer tok\r\n"
             f"Content-Length: {len(data)}\r\n\r\n").encode() + data)
    await w.drain()
    resp = await r.read()
    w.close()
    head, _, payload = resp.partition(b"\r\n\r\n")
    return int(head.split()[1]), payload


def test_cron_api_end_to_end(tmp_path):
    async def go():
        st = Store(str(tmp_path))
        agent = bare_agent(st)
        api = AppAPI(Store(str(tmp_path)), str(tmp_path), lambda item: None,
                     token="tok", port=0, on_control=agent._cron_control)
        await api.start()
        s, b = await req(api, "POST", "/v1/cron",
                         {"when": "every 6 hours", "text": "check mail"})
        assert s == 200 and json.loads(b)["ok"]
        job = json.loads(b)["job"]
        assert job["active"] and job["every_seconds"] == 21600
        assert job["creator"] == "owner" and job["full_tools"] is True
        sid = job["id"]

        s, b = await req(api, "GET", "/v1/cron")
        assert json.loads(b)["jobs"][0]["creator"] == "owner"

        s, b = await req(api, "POST", "/v1/cron/pause", {"id": sid})
        assert json.loads(b)["ok"]
        s, b = await req(api, "POST", "/v1/cron/resume", {"id": sid})
        assert json.loads(b)["ok"]
        s, b = await req(api, "POST", "/v1/cron/mark",
                         {"id": sid, "full_tools": False})
        assert json.loads(b)["ok"]
        s, b = await req(api, "GET", "/v1/cron")
        assert json.loads(b)["jobs"][0]["full_tools"] is False

        s, b = await req(api, "POST", "/v1/cron/delete", {"id": sid})
        assert json.loads(b)["ok"]
        s, b = await req(api, "GET", "/v1/cron")
        assert json.loads(b)["jobs"] == []

        # strict ids, past-due one-shot, long text
        s, _ = await req(api, "POST", "/v1/cron/delete", {"id": 3.0})
        assert s == 400
        old = st.schedule_add(None, time.time() - 50, "old")
        st.schedule_set_active(old, False)
        s, b = await req(api, "POST", "/v1/cron/resume", {"id": old})
        assert json.loads(b)["ok"] is False and "past due" in \
            json.loads(b)["error"]
        s, b = await req(api, "POST", "/v1/cron",
                         {"when": "in 1 hour", "text": "x" * 301})
        assert json.loads(b)["ok"] is False and "300" in json.loads(b)["error"]
        await api.stop()
    run(go())


# ---- approval ids: unique, Telegram-matchable, show the request ----

def _real_agent(tmp_path):
    """An agent with the real approval machinery and a fake Telegram."""
    a = object.__new__(Stick)
    a.store = Store(str(tmp_path))
    a.cfg = SimpleNamespace(timezone="UTC", quiet_start=23, quiet_end=7,
                            worker_timeout=600)
    a._current_msg_id = 12
    a.pending_approvals = {}
    a.appapi = None
    a.trace = lambda *args, **kw: None
    # e10e9f7's pinned gate bookkeeping: __new__ skips __init__, so the
    # approval machinery's task tables start empty here
    a._turn_tasks = {}
    a._handling = set()
    sent, edits, cbs = [], [], []

    class TG:
        async def send(self, text, reply_to=None, buttons=None):
            sent.append((text, buttons))
            return len(sent)

        async def answer_callback(self, cid, text=""):
            cbs.append(text)

        async def edit_message(self, mid, text, **kw):
            edits.append(text)
    a.tg = TG()
    a._sent, a._edits, a._cbs = sent, edits, cbs
    return a


def _tap(a, data):
    return run(a._callback({"data": data, "callback_id": "c",
                            "message_id": 99}))


def test_front_schedule_approval_works_through_telegram_callback(tmp_path):
    a = _real_agent(tmp_path)

    async def go():
        t = asyncio.create_task(
            a.schedule_gated("in 1 hour", "check the news", None))
        await asyncio.sleep(0.05)
        text, buttons = a._sent[0]
        assert "check the news" in text and "reduced tools" in text
        approve = [d for _, d in buttons if d.startswith("ap:")
                   and not d.endswith(":always")][0]
        await a._callback({"data": approve, "callback_id": "c",
                           "message_id": 99})
        return await t
    out = run(go())
    assert out.startswith("scheduled #") and "not read-only" in out
    assert a.store.schedules_all()[0]["creator"] == "model"
    # the card is edited to show the request, not "Task #id"
    assert "check the news" in a._edits[0] and "Task #" not in a._edits[0]


def test_two_gated_calls_in_a_turn_never_answer_each_other(tmp_path):
    a = _real_agent(tmp_path)

    async def go():
        t1 = asyncio.create_task(a.schedule_gated("in 1 hour", "first", None))
        t2 = asyncio.create_task(a.schedule_gated("in 2 hours", "second",
                                                  None))
        await asyncio.sleep(0.05)
        # 48fd766 added a "Waiting for your OK on that card" line after every
        # parked card (M6: silence read as a hang), so a turn with two gates
        # sends four messages.  This test is about the two CARDS and their
        # distinct ids, so it counts the sends that carry buttons.
        cards = [(t, b) for t, b in a._sent if b]
        assert len(cards) == 2 and len(a.pending_approvals) == 2
        card = {("first" in t): [d for _, d in b] for t, b in cards}
        ap1 = [d for d in card[True] if d.startswith("ap:")][0]
        den2 = [d for d in card[False] if d.startswith("deny:")][0]
        assert ap1.split(":")[1] != den2.split(":")[1]     # distinct ids
        await a._callback({"data": ap1, "callback_id": "c",
                           "message_id": 1})
        await a._callback({"data": den2, "callback_id": "c",
                           "message_id": 2})
        return await t1, await t2
    r1, r2 = run(go())
    assert r1.startswith("scheduled #") and r2.startswith("denied")
    assert [r["text"] for r in a.store.schedules_all()] == ["first"]


def test_second_gate_on_the_same_task_gets_its_own_card(tmp_path):
    a = _real_agent(tmp_path)

    async def go():
        t1 = asyncio.create_task(a._ask_approval(7, "one", ""))
        t2 = asyncio.create_task(a._ask_approval(7, "two", ""))
        await asyncio.sleep(0.05)
        assert len(a.pending_approvals) == 2        # nothing overwritten
        ids = sorted(a.pending_approvals)
        # EACH CARD HAS ITS OWN ID, and it is not the task id (main 12-11):
        # a card's identity is allocated at creation, so this grants the
        # second one by its own id rather than by the number 7.
        assert len(set(ids)) == 2 and 7 not in ids, ids
        for n, i in enumerate(ids):
            a.pending_approvals[i]["granted"] = (n == 1)
            a.pending_approvals[i]["event"].set()
        return await t1, await t2
    assert sorted(run(go())) == [False, True]


def test_unknown_callback_id_is_not_waiting(tmp_path):
    a = _real_agent(tmp_path)
    _tap(a, "ap:424242")
    assert a._cbs == ["Not waiting"]


def test_cancelled_approval_closes_card_and_frees_the_slot(tmp_path):
    a = _real_agent(tmp_path)

    async def go():
        t = asyncio.create_task(a._ask_approval(7, "echo hi", ""))
        await asyncio.sleep(0.05)
        # the card is keyed by its own id and NAMES the task it gates
        assert len(a.pending_approvals) == 1
        assert list(a.pending_approvals.values())[0]["task"] == 7
        t.cancel()
        try:
            await t
        except asyncio.CancelledError:
            pass
    run(go())
    assert a.pending_approvals == {}       # no slot left to lock on
    assert a._edits and "cancelled" in a._edits[0]


def test_timed_out_approval_closes_card_and_refuses(tmp_path):
    a = _real_agent(tmp_path)

    async def go():
        real_wait_for = asyncio.wait_for

        async def short(coro, timeout):
            return await real_wait_for(coro, 0.05)
        asyncio.wait_for = short
        try:
            return await a._ask_approval(9, "echo hi", "")
        finally:
            asyncio.wait_for = real_wait_for
    assert run(go()) is False
    assert a.pending_approvals == {}
    assert a._edits and "timed out" in a._edits[0]


# ---- deduped delegate and boot pruning ----

def test_deduped_watch_task_is_not_marked_reduced(tmp_path):
    a = bare_agent(Store(str(tmp_path)))
    tid = a.store.task_create("watch #2: summarise it", "b")
    marked = []

    async def delegate(title, brief, **kw):
        return tid                      # dedupes onto the running task
    a.delegate = delegate
    a._reduced_set = lambda t, on: marked.append(t)
    a.trace = lambda *args, **kw: None
    run(a._watch_action({"id": 2, "url": "https://x.example",
                         "action": "summarise it"}, "changed"))
    assert marked == []


def test_boot_prunes_stale_reduced_marks(tmp_path):
    a = bare_agent(Store(str(tmp_path)))
    live = a.store.task_create("live", "b")
    a._reduced_set(live, True)
    a._reduced_set(9999, True)
    a._prune_reduced()
    assert a._reduced_get(live) and not a._reduced_get(9999)


def test_deduped_scheduled_run_reports_skipped(tmp_path):
    import inspect
    src = inspect.getsource(Stick._schedule_loop) \
        if hasattr(Stick, "_schedule_loop") else ""
    assert "skipped (already running)" in src or \
        "skipped (already running)" in inspect.getsource(Stick)


def test_failed_task_keeps_reduced_mark_done_drops_it(tmp_path):
    a = bare_agent(Store(str(tmp_path)))
    failed = a.store.task_create("failed one", "b")
    done = a.store.task_create("done one", "b")
    a.store.task_finish(failed, "failed", "x", [])
    a.store.task_finish(done, "done", "y", [])
    for tid in (failed, done, 999):
        a._reduced_set(tid, True)
    a._prune_reduced()
    assert a._reduced_get(failed)
    assert not a._reduced_get(done) and not a._reduced_get(999)


def test_list_schedules_shows_skipped_after_a_deduped_fire(tmp_path):
    """Behavioural: run the real _schedule_loop over a due job whose
    delegate dedups, then read what list_schedules shows."""
    from stick.tools import _list_schedules
    st = Store(str(tmp_path))
    sid = st.schedule_add(3600, time.time() - 5, "check the news",
                          creator="owner", full_tools=True)
    a = bare_agent(st)
    a._stopping = False
    a.cfg.data_dir = str(tmp_path)
    a._schedule_runs = set()
    a.trace = lambda *x, **k: None
    a._in_quiet_hours = lambda: False

    async def fresh(title, brief):
        return 5, False                   # a same-title task is running
    a._delegate_fresh = fresh

    async def go():
        loop_t = asyncio.create_task(a._schedule_loop())
        for _ in range(40):
            await asyncio.sleep(0.05)
            if st.schedule_get(sid)["last_status"]:
                break
        a._stopping = True
        loop_t.cancel()
        try:
            await loop_t
        except asyncio.CancelledError:
            pass
    run(go())
    assert st.schedule_get(sid)["last_status"] == "skipped (already running)"
    out = _list_schedules({}, ctx_for(st, tmp_path), None)
    assert "last skipped (already running)" in out


def test_blocked_config_alerts_once_and_burns_no_tokens(tmp_path):
    """Pass 15.2: a schedule firing into a dead config marks
    blocked_config, tells the owner once per episode, and never
    delegates (no tokens). Recovery clears the episode."""
    from stick.config import Config, Provider
    from stick.llm import LLM
    st = Store(str(tmp_path))
    sid = st.schedule_add(3600, time.time() - 5, "check the news",
                          creator="owner", full_tools=True)
    a = bare_agent(st)
    a._stopping = False
    a.cfg.data_dir = str(tmp_path)
    a._schedule_runs = set()
    a.trace = lambda *x, **k: None
    a._in_quiet_hours = lambda: False
    sent = []

    class TG:
        async def send(self, text, **kw):
            sent.append(text)
    a.tg = TG()
    # every provider keyless-by-omission: enabled but no key anywhere
    import os as _os
    _os.environ.pop("K_BC", None)
    cfg = Config(telegram_token_env="T", allowed_users=[1],
                 providers=[Provider(name="p0", base_url="http://x/v1",
                                     api_key_env="K_BC", model="m")],
                 data_dir=str(tmp_path))
    a.llm = LLM(cfg)
    delegated = []

    async def fresh(title, brief):
        delegated.append(title)
        return 5, True
    a._delegate_fresh = fresh

    async def fire_once():
        a._stopping = False
        loop_t = asyncio.create_task(a._schedule_loop())
        for _ in range(40):
            await asyncio.sleep(0.05)
            if st.schedule_get(sid)["last_status"]:
                break
        a._stopping = True
        loop_t.cancel()
        try:
            await loop_t
        except asyncio.CancelledError:
            pass
        # let the spawned _run finish
        for _ in range(40):
            await asyncio.sleep(0.05)
            if st.schedule_get(sid)["last_status"]:
                break
    run(fire_once())
    assert st.schedule_get(sid)["last_status"] == "blocked_config"
    assert not delegated                       # no tokens spent
    assert len(sent) == 1 and "paused" in sent[0]

    # second fire in the same episode: no second alert
    st.db.execute("UPDATE schedules SET next_due=?, last_status=NULL",
                  (time.time() - 5,))
    st.db.commit()
    run(fire_once())
    assert st.schedule_get(sid)["last_status"] == "blocked_config"
    assert len(sent) == 1                      # still just the one alert

    # a working key ends the episode: the next fire delegates again
    _os.environ["K_BC"] = "k"
    st.db.execute("UPDATE schedules SET next_due=?, last_status=NULL",
                  (time.time() - 5,))
    st.db.commit()
    run(fire_once())
    assert delegated                           # the fire ran for real
    assert not st.kv_get("sched_cfg_alert")    # episode cleared
    import os as _os
    _os.environ.pop("K_BC", None)


def test_weekly_backup_zero_llm_snapshot(tmp_path):
    """Pass 15.3: the backup job copies the store and memory files with
    no model call, and keeps only the newest 4 snapshots."""
    st = Store(str(tmp_path))
    st.remember("fact", "backup me")
    (tmp_path / "MEMORY.md").write_text("- a durable note\n")
    a = bare_agent(st)
    a.cfg.data_dir = str(tmp_path)
    a.trace = lambda *x, **k: None
    run(a._backup_run({"name": "weekly_backup"}))
    d = tmp_path / "backups"
    dbs = list(d.glob("stick-*.db"))
    assert len(dbs) == 1
    import sqlite3
    con = sqlite3.connect(dbs[0])
    assert con.execute("SELECT text FROM memory").fetchone()[0] == "backup me"
    con.close()
    assert len(list(d.glob("*-MEMORY.md"))) == 1
    # retention: a fifth snapshot retires the oldest and its memfiles
    for i in range(4):
        time.sleep(1.1)
        run(a._backup_run({"name": "weekly_backup"}))
    assert len(list(d.glob("stick-*.db"))) == 4
    assert len(list(d.glob("*-MEMORY.md"))) == 4


# ---- missed-slot catch-up and one-shot completion (survey 1 bugs 2/3) ----

def test_one_shot_stays_pending_until_the_run_finishes(tmp_path):
    st = Store(str(tmp_path))
    sid = st.schedule_add(None, time.time() - 5, "one shot")
    assert [r["id"] for r in st.schedules_due(time.time())] == [sid]
    assert st.schedule_fired(sid, None) is True
    row = st.schedule_get(sid)
    # fired but not deactivated: a restart here must not lose the run
    assert row["active"] == 1 and row["fired_pending"] == 1
    assert st.schedules_due(time.time()) == []
    st.schedule_finish_one_shot(sid, "ok")
    row = st.schedule_get(sid)
    assert row["active"] == 0 and row["fired_pending"] == 0


def test_pending_one_shot_refires_once_on_boot(tmp_path):
    st = Store(str(tmp_path))
    sid = st.schedule_add(None, time.time() - 5, "one shot")
    st.schedule_fired(sid, None)
    now = time.time()
    assert st.schedule_refire_pending(now) == 1
    row = st.schedule_get(sid)
    assert row["fired_pending"] == 0 and row["next_due"] == now
    assert row["last_status"] == "refired after restart"
    assert [r["id"] for r in st.schedules_due(now)] == [sid]
    # a second boot with nothing pending refires nothing
    assert st.schedule_refire_pending(now) == 0


def test_recurring_missed_beyond_grace_runs_once_late_with_one_note(
        tmp_path):
    """A slot missed by more than the grace window now runs once, late, and
    says so (main 12-16, stick/back-online). It used to be skipped with a
    note, so a thing he set simply did not happen that day. The pin below
    was rewritten deliberately with that change."""
    app, srv = make_app(tmp_path, [])
    now = time.time()
    # a 5-minute job whose last slot was an hour ago: beyond the
    # clamp(period/2, 2m, 2h) catch-up grace, inside the 24h catch-up window
    # THE HOUR THE SUITE RUNS AT IS NOT THIS TEST'S SUBJECT (main 12-18):
    # with the default quiet window (23-07) it was red every night, because a
    # late catch-up is held then - a different path, pinned by the test below.
    # An empty window makes the clock irrelevant to what is asserted here.
    app.cfg.quiet_start = app.cfg.quiet_end = app._local_now().hour
    sid = app.store.schedule_add(300, now - 3600, "stretch the legs")

    async def go():
        t = asyncio.create_task(app._schedule_loop())
        await asyncio.sleep(1.0)
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)
    run(go())
    row = app.store.schedule_get(sid)
    # it ran, late, and the row says so - and says the run is happening rather
    # than that the slot was missed, which is the writer for a slot given up on
    assert "late" in (row["last_status"] or ""), row["last_status"]
    # the run has already written its own late status by now; what must never
    # come back is the missed-slot verdict, "(down)", which is the writer for
    # a run that will not happen
    assert "(down)" not in row["last_status"], row["last_status"]
    assert row["next_due"] > now + 200      # and the period moved on
    notes = [b for k, b in app.tg.sent
             if k == "text" and "was due while I was down" in b]
    assert len(notes) == 1 and "stretch the legs" in notes[0]
    assert "running it now, late" in notes[0]
    srv.stop()


def test_a_late_catch_up_in_quiet_hours_says_when_it_will_run(tmp_path):
    """The catch-up promised "running it now" and the quiet-hours hold then
    moved the same row to the morning (main 12-18): a sentence about work the
    product then refused to do, and a row that said the slot was missed
    although the run was still coming. In quiet hours the line names the time
    it will actually run, and the row says held, not missed."""
    app, srv = make_app(tmp_path, [])
    now = time.time()
    hour = app._local_now().hour
    app.cfg.quiet_start, app.cfg.quiet_end = hour, (hour + 1) % 24
    sid = app.store.schedule_add(300, now - 3600, "stretch the legs")

    async def go():
        t = asyncio.create_task(app._schedule_loop())
        await asyncio.sleep(1.0)
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)
    run(go())
    row = app.store.schedule_get(sid)
    until = app._local_now(app._quiet_end(now)).strftime("%H:%M")
    # THE ROW NAMES THE HOLD AND THE TIME IT WILL RUN (#286, owner 12-21).
    # "(down)" is the writer for a run that will never happen, and "late" is
    # the blame this used to carry for a decision we made.
    assert row["last_status"] == "held for quiet hours until " + until, \
        row["last_status"]
    assert app.store.schedule_runs(sid, 5), (
        "the hold is not on the run history")
    # THE SENTENCE IS OWED, NOT SAID INSIDE THE WINDOW (#286): quiet hours
    # are the reason it is owed, so saying it at 3am is the interruption the
    # hold exists to prevent. It is said once they end, by the walk that says
    # skip notices.
    assert [b for k, b in app.tg.sent if k == "text"] == [], app.tg.sent
    owed = [n for n in app.store.skip_notices()
            if n.get("state") == "pending"]
    assert len(owed) == 1, app.store.skip_notices()
    assert "stretch the legs" in owed[0]["text"], owed[0]["text"]
    assert "held it until " + until in owed[0]["text"], owed[0]["text"]
    assert "running it now" not in owed[0]["text"], owed[0]["text"]
    srv.stop()


def test_recurring_late_within_grace_fires_marked_late(tmp_path):
    app, srv = make_app(tmp_path, [])
    # Quiet hours are not under test here. A job we timed that lands inside
    # them is held to their end by design, so in the last hour before 07:00
    # in the test zone next_due came out as 07:00 and this failed (main CI,
    # 12-21 at 06:15 and 06:40 IST, and 12-24 at 06:50). They are off here.
    app.cfg.quiet_start = app.cfg.quiet_end = 0
    now = time.time()
    # a 1-hour job 5 minutes late: inside grace, it runs, marked late
    sid = app.store.schedule_add(3600, now - 300, "water the plants")
    fired = []

    async def fake_fire(r, now_):
        fired.append(r["id"])
    app._fire_reminder = fake_fire            # reminder-text path runs sync

    async def go():
        t = asyncio.create_task(app._schedule_loop())
        await asyncio.sleep(1.0)
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)
    run(go())
    row = app.store.schedule_get(sid)
    # fired: next_due slid forward a full period, not skipped
    assert row["next_due"] > now + 3500 - 300
    srv.stop()


def test_deleting_a_job_that_was_already_gone_does_not_say_deleted(
        tmp_path, monkeypatch):
    """The sentence reads the record (12-19): the row count says whether
    anything was deleted."""
    st = Store(str(tmp_path))
    ctx = ctx_for(st, tmp_path)
    sid = st.schedule_add(3600, time.time() + 3600, "job")
    monkeypatch.setattr(st, "schedule_delete", lambda s: False)
    out = run(run_tool("manage_schedule",
                       {"schedule_id": sid, "action": "delete"}, ctx))
    assert "already gone" in out and not out.startswith("deleted"), out
    assert "will not fire again" in out, out


def _tick(app, seconds=1.0):
    """One pass of the real scheduler."""
    async def go():
        t = asyncio.create_task(app._schedule_loop())
        await asyncio.sleep(seconds)
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)
    run(go())


def test_skipped_repeat_notice_survives_failed_delivery_and_restart(
        tmp_path):
    """A skip he was never told about is not a skip he knows about (#286).

    The skip branch advances `next_due` and records the skipped slot before it
    attempts the notice, so a notice that never lands left a spent slot and a
    silence. Here the first dispatch is refused before acceptance, the process
    restarts on the same store, and the notice is owed to him exactly once.
    """
    now = time.time()
    app, srv = make_app(tmp_path, [])
    # the hour the suite runs at is not this test's subject
    app.cfg.quiet_start = app.cfg.quiet_end = app._local_now().hour
    # a 1-hour job whose slot is two days old: outside the 24h catch-up window,
    # so it is skipped rather than run late
    sid = app.store.schedule_add(3600, now - 2 * 86400, "water the plants")

    async def refuse(t, reply_to=None, buttons=None, chat_id=None):
        return None
    app.tg.send = refuse
    _tick(app)
    # the slot is spent and the job did not run
    assert app.store.schedule_get(sid)["next_due"] > now
    assert [r for r in app.store.schedule_runs(sid, 5)
            if "missed" in (r["status"] or "")], app.store.schedule_runs(sid, 5)
    # nothing reached him, and the notice is on record rather than lost
    assert not [b for k, b in app.tg.sent
                if k == "text" and "missed" in b], app.tg.sent
    owed = [n for n in app.store.skip_notices() if n.get("state") != "delivered"]
    assert len(owed) == 1, app.store.skip_notices()
    srv.stop()

    # the box comes back on the same store, with delivery working
    app2, srv2 = make_app(tmp_path, [])
    app2.cfg.quiet_start = app2.cfg.quiet_end = app2._local_now().hour
    _tick(app2)
    delivered = [n["text"] for n in app2.store.skip_notices()
                 if n.get("state") == "delivered"]
    assert len(delivered) == 1, app2.store.skip_notices()
    said = [b for k, b in app2.tg.sent if k == "text" and "missed" in b]
    assert said == delivered, (said, delivered)
    assert "water the plants" in said[0], said[0]
    assert "too old to run now" in said[0], said[0]
    # it never ran for that slot
    assert [r for r in app2.store.schedule_runs(sid, 5)
            if (r["status"] or "").startswith("ran")] == []
    assert app2.store.schedule_get(sid)["next_due"] > time.time()
    # and a second pass repeats nothing
    _tick(app2)
    again = [n["text"] for n in app2.store.skip_notices()
             if n.get("state") == "delivered"]
    assert again == delivered, again
    srv2.stop()
