"""Everything it holds, in a file he can read, with nothing secret in it."""

import os
import stat

from stick import export
from stick.store import Store


def _corpus(tmp_path):
    st = Store(str(tmp_path))
    now = 1_800_000_000.0
    i = st.remember("fact", "the gym membership costs 1500 rupees a month",
                    source="chat", trust="owner")
    st.db.execute("UPDATE memory SET ts=?, source_message_id=? WHERE id=?",
                  (now - 195 * 86400, 41, i))
    old = st.remember("fact", "mom's flight is at 6pm", source="chat",
                      trust="owner")
    new = st.remember("fact", "no, mom's flight is 9pm", source="chat",
                      trust="owner")
    st.db.execute("UPDATE memory SET superseded_by=?, valid_to=? WHERE id=?",
                  (new, now - 86400, old))
    st.remember("note", "the plumber comes on Tuesday", source="chat")
    st.db.execute(
        "INSERT INTO commitments (text, due, status, created_at, origin) "
        "VALUES (?,?,?,?,?)",
        ("send the signed lease back", now + 86400, "open", now, "chat"))
    st.db.execute(
        "INSERT INTO constraints (text, origin, created_at, active) "
        "VALUES (?,?,?,?)", ("no calls before 9am", "owner", now, 1))
    st.db.execute(
        "INSERT INTO people (name, relation, notes, trust, source, created, "
        "updated) VALUES (?,?,?,?,?,?,?)",
        ("Meera", "sister", "lives in Chennai", "owner", "chat", now, now))
    st.db.execute(
        "INSERT INTO reminders (due, text, fired) VALUES (?,?,?)",
        (now + 3600, "call the dentist", 0))
    st.db.execute(
        "INSERT INTO schedules (text, every_seconds, next_due, active, "
        "creator) VALUES (?,?,?,?,?)",
        ("the weekly review", 604800, now + 7200, 1, "owner"))
    st.db.commit()
    return st, now


def test_the_export_has_every_section_and_counts(tmp_path):
    st, now = _corpus(tmp_path)
    res = export.write(st, now=now)
    text = open(res["path"], encoding="utf-8").read()
    for heading in ("# What I hold about you", "## Facts (", "## Retired facts",
                    "## Notes (", "## Commitments (", "## Rules you set (",
                    "## People (", "## Reminders (", "## Scheduled work (",
                    "## What is not in this file"):
        assert heading in text, heading
    c = res["counts"]
    assert c["facts"] == 2            # the two flight facts, one live
    assert c["retired"] == 1
    assert c["notes"] == 1 and c["commitments"] == 1 and c["constraints"] == 1
    assert c["people"] == 1 and c["reminders"] == 1 and c["schedules"] == 1


def test_each_fact_says_when_where_and_whether_it_is_current(tmp_path):
    st, now = _corpus(tmp_path)
    text = open(export.write(st, now=now)["path"], encoding="utf-8").read()
    assert ("- the gym membership costs 1500 rupees a month - you told me "
            "2026-07-04") in text
    assert "from chat, message #41" in text
    assert "confirmed" in text and "fact" in text


def test_a_retired_fact_appears_as_retired_with_its_date(tmp_path):
    st, now = _corpus(tmp_path)
    text = open(export.write(st, now=now)["path"], encoding="utf-8").read()
    live_part, retired_part = text.split("## Retired facts")
    assert "mom's flight is at 6pm" not in live_part
    assert "[retired] mom's flight is at 6pm" in retired_part
    assert "retired 2027-01-" in retired_part


def test_a_credential_is_redacted_and_named(tmp_path):
    st = Store(str(tmp_path))
    now = 1_800_000_000.0
    st.remember("fact", "my openrouter key is sk-or-v1-0123456789abcdef0123",
                source="chat")
    st.remember("fact", "the wifi password: hunter2", source="chat")
    st.remember("fact", "the card number is 4111111111111111", source="chat")
    res = export.write(st, now=now)
    text = open(res["path"], encoding="utf-8").read()
    assert "sk-or-v1-0123456789abcdef0123" not in text
    assert "4111111111111111" not in text
    assert "[redacted credential]" in text
    assert "[redacted long number]" in text
    assert res["redacted"] >= 2
    assert "Redacted in this export" in text
    assert "the value is not in this file" in text


def test_the_file_says_what_is_not_included(tmp_path):
    st, now = _corpus(tmp_path)
    text = open(export.write(st, now=now)["path"], encoding="utf-8").read()
    tail = text.split("## What is not in this file")[1]
    assert "chat history" in tail
    assert "key store" in tail
    assert "not mine to copy" in tail


def test_the_reply_is_counts_and_a_path_not_a_wall(tmp_path):
    st, now = _corpus(tmp_path)
    res = export.write(st, now=now)
    line = export.summary(res)
    assert line.startswith("everything I hold about you is in a file: ")
    assert "2 facts" in line and "1 people" in line
    assert res["path"] in line
    assert len(line.splitlines()) == 2          # the counts, then the path
    assert os.path.exists(res["path"])
    mode = stat.S_IMODE(os.stat(res["path"]).st_mode)
    assert mode == 0o600, oct(mode)


def test_the_tool_writes_the_file_and_answers_with_it(tmp_path):
    from stick import tools
    st, now = _corpus(tmp_path)

    class Ctx:
        store = None
    Ctx.store = st
    out = tools._memory_export({}, Ctx(), None)
    assert "everything I hold about you is in a file:" in out
    path = out.splitlines()[-1]
    assert os.path.exists(path) and path.endswith(".md")
    assert "memory_export" in tools.TOOLSETS["memory"]
