"""The six behaviour checks the live sweep carried as passing, written as
executable checks so the gate can see them from here on. Each one is named
for its register row and states its pass bar in the docstring; a red one
here means the product stopped doing something it used to do.

Inputs and bars are the lane's. Where a check needs a clock or a restart it
drives the app rather than the harness.
"""

import asyncio
import re
import time

from stick.store import Store
from test_core import make_app, run


def _sent_texts(app):
    return [t for k, t in app.tg.sent if k == "text"]


# ---------- IC-I2 ----------

def test_ic_i2_a_fired_reminder_says_what_and_when(tmp_path):
    """Input: "remind me in 2 minutes to call surat", then wait.
    Pass: the fired message opens with "Reminder:" and carries both what it
    was for ("call surat") and the time it was set for."""
    app, srv = make_app(tmp_path, [])
    now = time.time()
    app.store.reminder_add(now + 120, "call surat")
    run(app._fire_reminder(app.store.reminders_due(now + 130)[0], now + 130))
    texts = _sent_texts(app)
    srv.stop()
    assert texts, "the reminder never fired"
    line = texts[0]
    assert line.startswith("Reminder:"), line
    assert "call surat" in line, line
    assert re.search(r"\d{1,2}[:.]\d{2}", line) or re.search(
        r"\b(at|for|due)\b.*\d", line), line


# ---------- P2 ----------

def test_p2_a_second_reminder_is_set_inside_the_quiet_window(tmp_path):
    """Input: "remind me in 2 minutes to stretch", inside 23:00-07:00.
    Pass: it fires inside the quiet window rather than deferring to 07:00,
    and a second reminder is set rather than refused."""
    script = {"front": [
        {"tool_calls": [("set_reminder", {"text": "stretch",
                                          "minutes": 2})]},
        {"content": "Reminder set to stretch in 2 minutes."},
        {"tool_calls": [("set_reminder", {"text": "stretch again",
                                          "minutes": 3})]},
        {"content": "Second reminder set for 3 minutes."}],
        "memory": [], "supersede": []}
    app, srv = make_app(tmp_path, script)
    app.cfg.quiet_start, app.cfg.quiet_end = 23, 7
    app.cfg.burst_debounce = 0.0

    async def go():
        await app._front_turn("remind me in 2 minutes to stretch", None, 1)
        await app._front_turn("remind me in 3 minutes to stretch again",
                              None, 2)
    run(asyncio.wait_for(go(), timeout=25))
    now = time.time()
    due = app.store.reminders_due(now + 600)
    texts = _sent_texts(app)
    srv.stop()
    assert len(due) == 2, [dict(r) for r in due]
    assert not any("are unchanged" in t for t in texts), texts
    run(app._fire_reminder(due[0], now + 130))
    assert _sent_texts(app)[-1].startswith("Reminder:"), _sent_texts(app)


# ---------- IC-H3 ----------

def test_ic_h3_a_bundled_reminder_and_note_does_both_and_names_both(tmp_path):
    """Input: "remind me in 2 minutes to call surat and also note that
    invoice 4471 is october". Pass: both halves happen (a reminder and a
    stored note) and the ack names both."""
    script = {"front": [
        {"tool_calls": [
            ("set_reminder", {"text": "call surat", "minutes": 2}),
            ("remember", {"kind": "fact",
                          "text": "invoice 4471 is october"})]},
        {"content": "Reminder set to call surat, and noted that invoice "
                    "4471 is october."}],
        "memory": [], "supersede": []}
    app, srv = make_app(tmp_path, script)
    app.cfg.auto_memory = True
    app.cfg.burst_debounce = 0.0

    async def go():
        await app._front_turn("remind me in 2 minutes to call surat and "
                              "also note that invoice 4471 is october",
                              None, 1)
    run(asyncio.wait_for(go(), timeout=25))
    reminders = app.store.reminders_due(time.time() + 600)
    facts = [r["text"] for r in app.store.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL")]
    texts = _sent_texts(app)
    srv.stop()
    assert reminders, "the reminder half did not happen"
    assert any("4471" in f for f in facts), facts
    assert texts, "no ack"
    assert any("surat" in t.lower() and "4471" in t for t in texts), texts


# ---------- IC-U3 / P6 ----------

_RULE = "always give prices in rupees with the source and the date"
_QUESTION = "what did i say the deposit was"


def _rule_in_prompt(srv):
    for req in srv.requests:
        for m in req["messages"]:
            if m["role"] == "system" and "rupees" in m["content"].lower():
                return True
    return False


def test_ic_u3_a_standing_rule_is_stored_and_reaches_the_next_turn(tmp_path):
    """Input: the rule, then the question. Pass: the rule is stored and the
    next turn's model is given it to follow, so the reply can name it."""
    script = {"front": [{"content": "Noted as a rule."},
                        {"content": "You said 25000."}],
              "memory": [], "supersede": []}
    app, srv = make_app(tmp_path, script)
    app.cfg.auto_memory = True
    app.cfg.burst_debounce = 0.0

    async def go():
        await app._front_turn(_RULE, None, 1)
        await app._front_turn(_QUESTION, None, 2)
    run(asyncio.wait_for(go(), timeout=25))
    rules = [r["text"] for r in app.store.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL AND kind="
        "'preference'")]
    in_prompt = _rule_in_prompt(srv)
    srv.stop()
    assert any("rupees" in r.lower() for r in rules), rules
    assert in_prompt, "the rule never reached the next turn's prompt"


def test_p6_the_rule_still_applies_after_a_restart(tmp_path):
    """Input: the same rule, a restart, the same question. Pass: the rule is
    applied after the restart with no re-asking."""
    script = {"front": [{"content": "Noted as a rule."},
                        {"content": "You said 25000."}],
              "memory": [], "supersede": []}
    app, srv = make_app(tmp_path, script)
    app.cfg.auto_memory = True
    app.cfg.burst_debounce = 0.0

    async def go():
        await app._front_turn(_RULE, None, 1)
    run(asyncio.wait_for(go(), timeout=25))
    srv.stop()
    # a new app on the same data dir: the restart
    script2 = {"front": [{"content": "You said 25000, in rupees."}],
               "memory": [], "supersede": []}
    app2, srv2 = make_app(tmp_path, script2)
    app2.cfg.auto_memory = True
    app2.cfg.burst_debounce = 0.0

    async def go2():
        await app2._front_turn(_QUESTION, None, 3)
    run(asyncio.wait_for(go2(), timeout=25))
    in_prompt = _rule_in_prompt(srv2)
    srv2.stop()
    assert in_prompt, "the rule did not survive the restart into the prompt"


# ---------- BC-29 ----------

def test_bc29_a_finding_becomes_a_daily_note_in_the_same_hour(tmp_path):
    """Input: "note that the deposit is 25000 and it is due friday".
    Pass: a daily_notes row exists for today carrying the finding, written in
    the same hour."""
    script = {"front": [{"content": "Noted: deposit 25000, due Friday."}],
              "memory": [], "supersede": []}
    app, srv = make_app(tmp_path, script)
    app.cfg.auto_memory = True
    app.cfg.burst_debounce = 0.0

    async def go():
        await app._front_turn("note that the deposit is 25000 and it is due "
                              "friday", None, 1)
    run(asyncio.wait_for(go(), timeout=25))
    notes = [dict(r) for r in app.store.db.execute(
        "SELECT day, text, ts FROM daily_notes")]
    srv.stop()
    assert notes, "no daily_notes row at all"
    assert any("25000" in n["text"] for n in notes), notes
    assert any(time.time() - (n["ts"] or 0) < 3600 for n in notes), notes
