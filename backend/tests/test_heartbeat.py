import asyncio
import os
import time

from stick import heartbeat as hb
from stick.store import Store


def run(c):
    return asyncio.run(c)


def noon():
    t = time.localtime()
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 12, 0, 0, 0, 0, -1))


def make(tmp_path, reply="SILENT", **kw):
    st = Store(str(tmp_path))
    calls, sent = [], []

    async def chat(msgs):
        calls.append(msgs)
        if isinstance(reply, Exception):
            raise reply
        return reply

    async def send(text):
        sent.append(text)
    h = hb.Heartbeat(st, str(tmp_path), chat, send, now=noon, **kw)
    return h, st, calls, sent


def test_quiet_hours_wrap_and_plain():
    assert hb.in_quiet_hours(23, 23, 7) and hb.in_quiet_hours(3, 23, 7)
    assert not hb.in_quiet_hours(7, 23, 7) and not hb.in_quiet_hours(12, 23, 7)
    assert hb.in_quiet_hours(2, 1, 5) and not hb.in_quiet_hours(5, 1, 5)
    assert not hb.in_quiet_hours(3, 3, 3)


def test_no_file_means_no_model_call(tmp_path):
    h, st, calls, sent = make(tmp_path)
    assert run(h.tick()) == "no_checklist" and calls == [] and sent == []


def test_comment_only_file_means_no_model_call(tmp_path):
    h, st, calls, sent = make(tmp_path)
    hb.ensure_file(str(tmp_path))
    assert os.path.exists(hb.checklist_path(str(tmp_path)))
    open(hb.checklist_path(str(tmp_path)), "w").write(
        "# title\n<!-- note -->\n\n")
    assert hb.read_checklist(str(tmp_path)) == ""
    assert run(h.tick()) == "no_checklist" and calls == []


def test_starter_file_is_active(tmp_path):
    hb.ensure_file(str(tmp_path))
    assert "promised" in hb.read_checklist(str(tmp_path))


def test_ensure_file_keeps_existing(tmp_path):
    p = hb.checklist_path(str(tmp_path))
    open(p, "w").write("- mine\n")
    hb.ensure_file(str(tmp_path))
    assert open(p).read() == "- mine\n"


def test_silent_reply_sends_nothing(tmp_path):
    h, st, calls, sent = make(tmp_path, reply=" silent. ")
    hb.ensure_file(str(tmp_path))
    assert run(h.tick()) == "silent" and sent == [] and len(calls) == 1
    assert "Checklist" in calls[0][1]["content"]


def test_message_sent_once_then_deduped(tmp_path):
    h, st, calls, sent = make(tmp_path, reply="Your report failed.")
    hb.ensure_file(str(tmp_path))
    assert run(h.tick()) == "sent"
    assert run(h.tick()) == "duplicate"
    assert sent == ["Your report failed."]


def test_error_is_swallowed(tmp_path):
    h, st, calls, sent = make(tmp_path, reply=RuntimeError("down"))
    hb.ensure_file(str(tmp_path))
    assert run(h.tick()) == "error" and sent == []


def test_quiet_hours_skip_everything(tmp_path):
    st = Store(str(tmp_path))
    hb.ensure_file(str(tmp_path))
    calls = []

    async def chat(m):
        calls.append(m)
        return "hi"

    async def send(t):
        pass
    t = time.localtime()
    three = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 3, 0, 0, 0, 0, -1))
    h = hb.Heartbeat(st, str(tmp_path), chat, send, 23, 7, now=lambda: three)
    assert run(h.tick()) == "quiet" and calls == []


def test_parse_reply():
    assert hb.parse_reply("") == "" and hb.parse_reply(None) == ""
    assert hb.parse_reply("HEARTBEAT_OK") == ""
    assert hb.parse_reply("**SILENT**") == ""
    assert hb.parse_reply("SILENT, nothing needs you") == ""
    assert hb.parse_reply("Reminder at 5 matters") == "Reminder at 5 matters"
    assert len(hb.parse_reply("x" * 5000)) == hb.MAX_REPLY


def test_state_lists_running_task_and_reminder(tmp_path):
    st = Store(str(tmp_path))
    st.task_create("Compare phones", "brief")
    st.reminder_add(time.time() + 600, "call mom")
    s = hb.build_state(st, time.time())
    assert "running: Compare phones" in s and "call mom" in s
    assert hb.build_state(Store(str(tmp_path / "e")), time.time()) \
        == "No tasks or reminders."


def test_due(tmp_path):
    h, st, *_ = make(tmp_path, minutes=30)
    assert h.due()
    st.kv_set(hb.KV_AT, str(noon() - 60))
    assert not h.due()
    st.kv_set(hb.KV_AT, str(noon() - 3600))
    assert h.due()
    h.minutes = 0
    assert not h.due()


def test_register_hook(tmp_path):
    class C:
        data_dir = str(tmp_path)
        quiet_start, quiet_end, heartbeat_minutes = 23, 7, 15

    class A:
        cfg = C()
        store = Store(str(tmp_path))
    a = A()
    h = hb.register(a)
    assert a.heartbeat is h and h.minutes == 15
