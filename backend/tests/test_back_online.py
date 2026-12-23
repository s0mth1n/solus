"""Coming back after the box was down is said, and nothing is lost.

One line for the gap, the messages answered in order and once each, a
missed schedule run late and said so, a long outage summarised instead of
replayed, and anything that will not be answered named rather than dropped
(main 12-16).
"""

import asyncio
import re
import json
import time

import pytest

from stick import backonline
from test_core import make_app, run


def _app(tmp_path):
    return make_app(tmp_path, {"front": [{"content": "?"}]})


def _said(app):
    return [b for k, b in app.tg.sent if k == "text"]


def test_the_boot_line_says_how_long_and_what_was_missed(tmp_path):
    app, srv = _app(tmp_path)
    try:
        now = time.time()
        app.store.kv_set("alive_ts", str(now - 2 * 3600 - 600))
        app.store.kv_set("pending_msgs", json.dumps(
            {"7": "book me a table for two on friday"}))
        run(app._boot_recovery())
        said = "\n".join(_said(app))
        # ONE message about coming back: the gap is in it, not in a second
        assert "I was down for 2 hours 10 minutes" in said, said
        assert "table for two" in said, said
    finally:
        srv.stop()


def test_a_long_outage_is_summarised_not_replayed(tmp_path):
    app, srv = _app(tmp_path)
    try:
        now = time.time()
        app.store.kv_set("alive_ts", str(now - 3 * 86400))
        app.store.kv_set("pending_msgs", json.dumps({
            str(i): f"message number {i} with some detail in it"
            for i in range(1, 8)}))
        run(app._boot_recovery())
        said = _said(app)
        assert "I was down for 3 days" in said[0], said
        assert "7 messages arrived" in said[0], said[0]
        # summarised: the individual texts are not replayed at him
        assert "message number 1" not in said[0], said[0]
        assert "message number 2" not in said[0], said[0]
    finally:
        srv.stop()


def test_nothing_from_the_gap_is_dropped_without_being_named(tmp_path):
    # the pure rule: every kind of thing from the gap appears in the line
    line = backonline.boot_line(
        900, messages=["a message"], schedules=["the 4am drill"],
        tasks=["Pune flights"])
    for bit in ("15 minutes", "a message", "the 4am drill", "Pune flights"):
        assert bit in line, line
    # and an empty gap says so rather than saying nothing
    assert "Nothing came in" in backonline.boot_line(900)


def test_a_missed_schedule_runs_once_and_says_it_was_late(tmp_path):
    app, srv = _app(tmp_path)
    try:
        # THIS TEST IS ABOUT A LATE RUN, NOT ABOUT QUIET HOURS (12-17): with
        # the default 23-7 window the fire is deferred instead of running,
        # so the run it looks for does not exist and the test was red for
        # six hours a night and green the rest of the day.
        app.cfg.quiet_start = app.cfg.quiet_end = 0
        now = time.time()
        sid = app.store.schedule_add(
            3600, now - 3 * 3600, "check the flights")
        app.store.kv_set("alive_ts", str(now - 3 * 3600))

        async def go():
            loop = asyncio.create_task(app._schedule_loop())
            await asyncio.sleep(0.3)
            loop.cancel()
        run(go())
        said = [t for t in _said(app) if "was due while I was down" in t]
        assert len(said) == 1, _said(app)
        assert "running it now, late" in said[0]
        runs = app.store.schedule_runs(sid, 10)
        assert any("late" in (r["status"] or "") for r in runs), runs
        # it ran once, not once per missed hour
        assert len([r for r in runs if "late" in (r["status"] or "")]) == 1
    finally:
        srv.stop()


def test_a_schedule_too_old_to_run_is_named_not_dropped(tmp_path):
    app, srv = _app(tmp_path)
    try:
        now = time.time()
        app.store.schedule_add(3600, now - 3 * 86400,
                               "check the flights")

        async def go():
            loop = asyncio.create_task(app._schedule_loop())
            await asyncio.sleep(0.3)
            loop.cancel()
        run(go())
        said = [t for t in _said(app) if "too old to run now" in t]
        assert len(said) == 1, _said(app)
        assert "check the flights" in said[0]
        # THE SENTENCE HAS TWO BRANCHES, AND THIS SETUP TAKES THE OTHER ONE
        # (12-18). One missed slot says "next at"; more than one says how many
        # runs went by and when it picks up. This schedule is hourly and three
        # days old, so it is the many branch - "next at" could never appear,
        # and the test had been red since the second branch was written. What
        # the test is for is that the next time is named rather than the
        # schedule dropped quietly, so that is what it reads.
        assert "picking up at" in said[0], said[0]
        assert re.search(r"\bpicking up at \d{1,2}:\d{2}\b", said[0]), said[0]
    finally:
        srv.stop()


def test_messages_sent_while_it_was_down_are_answered_once_each_in_order(
        tmp_path):
    app, srv = _app(tmp_path)
    batch = [{"message_id": 21, "text": "one"},
             {"message_id": 22, "text": "two"},
             {"message_id": 23, "text": "three"}]
    rounds = {"n": 0}

    async def poll():
        rounds["n"] += 1
        return list(batch) if rounds["n"] <= 2 else []

    app.tg.poll = poll
    app.tg.commit_offset = lambda: None
    answered = []

    async def route(item):
        # the real front door's guard: one Telegram message, one turn
        if await asyncio.to_thread(app.store.claim_message,
                                   item["message_id"]):
            answered.append(item["message_id"])

    app._route = route
    try:
        async def go():
            loop = asyncio.create_task(app._poll_loop())
            await asyncio.sleep(0.2)
            loop.cancel()
        run(go())
        assert answered == [21, 22, 23], answered   # in order, once each
    finally:
        srv.stop()
