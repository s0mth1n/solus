"""The board: the task rows as three columns, read over the app API.

What is running, what is waiting on him, what is finished - one card per task
row, newest first, every field taken from the row. A task in a status no
column names is not on the board rather than filed under the nearest one.
"""
import asyncio
import json

from solus.appapi import AppAPI
from solus.store import Store
from test_appapi import req


def _board(tmp_path, tasks):
    """A store with these tasks, and the board the app API returns."""
    async def go():
        st = Store(str(tmp_path))
        ids = []
        for title, status in tasks:
            tid = st.task_create(title, f"brief for {title}")
            if status != "running":
                st.task_finish(tid, status, f"result for {title}", [])
            ids.append(tid)
        api = AppAPI(st, str(tmp_path), token="tok", port=0,
                     on_message=lambda item: None)
        await api.start()
        try:
            s, body = await req(api, "GET", "/v1/board")
            return st, ids, s, json.loads(body)
        finally:
            await api.stop()
    return asyncio.run(go())


def test_the_board_puts_each_task_in_the_column_its_status_names(tmp_path):
    st, ids, s, b = _board(tmp_path, [
        ("compare two laptops", "running"),
        ("push the branch", "failed"),
        ("file the receipt", "done"),
        ("call the courier", "cancelled"),
    ])
    assert s == 200 and b["ok"] is True
    cols = {c["key"]: c for c in b["columns"]}
    assert [c["title"] for c in b["columns"]] == ["Doing", "Needs you", "Done"]
    assert [c["id"] for c in cols["doing"]["cards"]] == [ids[0]]
    assert sorted(c["id"] for c in cols["needs_you"]["cards"]) == \
        sorted([ids[1], ids[3]])
    assert [c["id"] for c in cols["done"]["cards"]] == [ids[2]]
    assert b["total"] == 4 and cols["doing"]["count"] == 1
    card = cols["doing"]["cards"][0]
    assert card["title"] == "compare two laptops"
    assert card["status"] == "running"
    assert card["has_result"] is False
    assert cols["done"]["cards"][0]["has_result"] is True


def test_the_newest_card_is_first_in_its_column(tmp_path):
    st, ids, s, b = _board(tmp_path, [
        ("first", "running"), ("second", "running"), ("third", "running"),
    ])
    cards = {c["key"]: c for c in b["columns"]}["doing"]["cards"]
    assert [c["id"] for c in cards] == [ids[2], ids[1], ids[0]]


def test_a_status_no_column_names_is_not_filed_under_the_nearest(tmp_path):
    st, ids, s, b = _board(tmp_path, [
        ("a task", "running"), ("a strange one", "archived"),
    ])
    assert b["total"] == 1
    every = [c["id"] for col in b["columns"] for c in col["cards"]]
    assert ids[1] not in every
    assert b["shown"] == 2          # it was read, and deliberately not placed


def test_the_limit_is_honoured_and_a_bad_one_is_a_400(tmp_path):
    async def go():
        st = Store(str(tmp_path))
        for i in range(5):
            st.task_create(f"task {i}", "b")
        api = AppAPI(st, str(tmp_path), token="tok", port=0,
                     on_message=lambda item: None)
        await api.start()
        try:
            s, body = await req(api, "GET", "/v1/board?limit=2")
            b = json.loads(body)
            assert s == 200 and b["shown"] == 2 and b["total"] == 2
            s, _ = await req(api, "GET", "/v1/board?limit=soon")
            assert s == 400
        finally:
            await api.stop()
    asyncio.run(go())


def test_the_board_is_read_only(tmp_path):
    async def go():
        st = Store(str(tmp_path))
        tid = st.task_create("a task", "b")
        api = AppAPI(st, str(tmp_path), token="tok", port=0,
                     on_message=lambda item: None)
        await api.start()
        try:
            s, _ = await req(api, "POST", "/v1/board", {})
            assert s == 404 or s == 405
            row = st.task_get(tid)
            assert row["status"] == "running"
        finally:
            await api.stop()
    asyncio.run(go())
