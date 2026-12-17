"""Dogfood capability round (6917ed8): G3 file URL, H1 reminder ack
ordering, D2 worker toolset/scope, D1 progress dedupe."""

import asyncio
import os
import re
from types import SimpleNamespace

from solus import tools
from solus.agent import Solus, _REMINDER_ACK_LEAD
from solus.appapi import AppAPI
from solus.store import Store


def run(c):
    return asyncio.run(c)


def ctx_for(store, tid=None, worker=False):
    ctx = tools.ToolContext(None, store)
    if tid is not None:
        ctx.task_id = tid
    ctx.is_worker = worker
    return ctx


# ---- G3: /v1/file serves every delivered file ----

def test_file_url_serves_delivered_file_outside_out(tmp_path):
    st = Store(str(tmp_path))
    # a worker wrote its deliverable to the data dir root, not out/
    real = tmp_path / "jaipur_packing_list.txt"
    real.write_text("packing list: charger, socks\n")
    tid = st.task_create("packing list", "b")
    st.task_finish(tid, "done", "ok", [str(real)])
    api = AppAPI(st, str(tmp_path), on_message=None)
    assert api._delivered_file("jaipur_packing_list.txt") == str(real)
    # unknown names and non-delivered files still 404
    assert api._delivered_file("solus.db") is None
    assert api._delivered_file("nope.txt") is None


# ---- H1: the reminder ack goes out at schedule time ----

def test_reminder_ack_sent_at_schedule_time(tmp_path):
    st = Store(str(tmp_path))
    sent = []
    # A REAL CONFIG AND THE REAL CLOCK (main 12-17). This double was hand
    # assembled, and the product started reading app.cfg.timezone and
    # app._local_now() on this path when the offset-versus-clock guard moved
    # onto the resolver (6e62b852), so the test went red with an AttributeError
    # that had nothing to do with the ack it pins. Stubbing a zone here would
    # hide a zone bug on this path instead of testing it, so the double carries
    # a real Config and calls the REAL _local_now, unbound, against itself.
    from solus.agent import Solus
    from solus.config import Config
    app = SimpleNamespace(
        cfg=Config(telegram_token_env="X", allowed_users=[7], providers=[],
                   data_dir=str(tmp_path)),
        tg=SimpleNamespace(send=lambda text, reply_to=None:
                           sent.append((text, reply_to)) or _noop()),
        _current_msg_id=7,
        _reminder_ack_mids=set())
    app._local_now = lambda ts=None: Solus._local_now(app, ts)

    async def go():
        app.tg.send = _async_send(sent)
        # the ack goes through the funnel now, not straight at the transport
        # (main 12-16): this fake stands in for the funnel and passes the
        # words on, so this pin is still about the ack's text and time. The
        # funnel's own record is pinned in tests/test_funnel_bypasses.py.
        async def _say(text, reply_to=None, **kw):
            await app.tg.send(text, reply_to=reply_to)
            return 1
        app._say = _say
        return await tools._set_reminder(
            {"minutes": 2, "text": "drink water"}, ctx_for(st), app)

    out = run(go())
    assert len(sent) == 1
    text, reply_to = sent[0]
    assert reply_to == 7
    row = st.db.execute("SELECT due, text FROM reminders").fetchone()
    # the rule: an ack always names the wall-clock time the reminder will
    # fire at, in the same words the row holds - a duration alone leaves him
    # reading back a time he has to work out himself
    from datetime import datetime as _dt
    from solus import usage as _u
    clock = _dt.fromtimestamp(row["due"], _u.TZ).strftime("%-I:%M %p")
    assert text == f"Reminder set for {clock} (in 2 minutes): drink water", text
    assert re.match(r"^Reminder set for \d{1,2}:\d{2} (?:AM|PM) "
                    r"\(in 2 minutes\): drink water$", text), text
    assert app._reminder_ack_mids == {7}
    assert "ack is sent" in out
    assert row["text"] == "drink water"


def _async_send(sent):
    async def s(text, reply_to=None):
        sent.append((text, reply_to))
    return s


async def _noop():
    return None


def test_late_reminder_ack_stripped_sentence_only():
    strip = lambda r: _REMINDER_ACK_LEAD.sub("", r, count=1).strip()
    # a lone ack is suppressed entirely
    assert strip("Reminder set for 2 minutes.") == ""
    assert strip("I'll remind you to drink water.") == ""
    # a compound reply keeps its real answers
    out = strip("Reminder set for 6pm. Imran at Tablecraft: +91 98220.")
    assert "Imran" in out and "Reminder set" not in out
    # no ack, no touch
    assert strip("Water reminder ran into an issue.") == \
        "Water reminder ran into an issue."


# ---- D2: workers and use_toolsets / file scope ----

def test_worker_catalog_has_no_use_toolsets():
    names = {t["function"]["name"] for t in tools.WORKER_TOOLS}
    assert "use_toolsets" not in names


def test_use_toolsets_soft_refuses_for_workers(tmp_path):
    st = Store(str(tmp_path))
    out = run(tools.run_tool("use_toolsets", {"enable": ["web"]},
                             ctx_for(st, worker=True)))
    # soft: never an "error" result, so the error cap never trips
    assert not out.startswith("error")
    assert "fixed at delegation" in out


def test_pdf_refused_when_brief_forbids_files(tmp_path):
    st = Store(str(tmp_path))
    brief = ("compare the two APIs and give me a short text answer\n\n"
             "Scope: do exactly what he asked and nothing else. No extra "
             "files, PDFs, reports or messages unless he asked for one.")
    tid = st.task_create("API comparison", brief)
    ctx = ctx_for(st, tid=tid, worker=True)
    out = run(tools.run_tool(
        "pdf", {"title": "APIs", "body": "x", "filename": "apis.pdf",
                      "kind": "prose"},
        ctx))
    assert "no files" in out
    assert not os.path.exists(tmp_path / "out" / "apis.pdf")


# ---- D1: identical progress lines go out once ----

def test_progress_nudge_never_repeats_a_line(tmp_path):
    a = object.__new__(Solus)
    a.store = Store(str(tmp_path))
    a.trace = lambda *args, **kw: None
    a.progress_after = 0
    tid = a.store.task_create("research the two APIs", "b")
    sent = []

    async def tg_send(text, reply_to=None):
        sent.append(text)

    a.tg = SimpleNamespace(send=tg_send)
    a._origin = lambda task_id, pop=False: None
    run(a._progress_nudge(tid, "research the two APIs"))
    run(a._progress_nudge(tid, "research the two APIs"))
    # THE LINE NOW CARRIES THE ELAPSED FIGURE (main 12-17): that is what makes
    # a second one information rather than a repeat, so the pin is the line's
    # shape and the fact that the second call added nothing - not its exact
    # text, which changes with the clock.
    assert len(sent) == 1, sent
    # EVERY WORD, with the clock as the only wildcard (12-17): a prefix plus a
    # separate "so far." let the middle of the sentence change unnoticed.
    assert re.fullmatch(r"Still on it: research the two APIs\. "
                        r"\d+ minutes? so far\.", sent[0]), sent
