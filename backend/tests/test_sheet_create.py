"""Creating a Google Sheet: write the rows, read them back, then say so.

The failure this file exists to prevent is a sheet reported as created when
its cells never landed. So the happy path checks the read-back, and a
read-back that disagrees is reported as not done rather than as done.
"""
import asyncio
from types import SimpleNamespace

import pytest

from stick import gauth, gsheets, secrets

READ_SCOPE = ("https://www.googleapis.com/auth/documents.readonly "
              "https://www.googleapis.com/auth/drive.readonly")
WRITE_SCOPE = ("https://www.googleapis.com/auth/documents "
               "https://www.googleapis.com/auth/drive.file")
LINK = "https://docs.google.com/spreadsheets/d/s-1/edit"


def run(c):
    return asyncio.run(c)


@pytest.fixture(autouse=True)
def _connected(tmp_path):
    secrets.configure(str(tmp_path))
    for name in gauth.NAMES:
        secrets.save(name, "fixture-not-a-real-credential",
                     ["oauth2.googleapis.com"])
    gauth.reset()
    yield
    gauth.reset()


class Ctx:
    cfg = SimpleNamespace(timezone="Asia/Calcutta", data_dir="/tmp")


def _token(monkeypatch, scope):
    """A token for this test only.

    Through monkeypatch, not a bare assignment: gauth._token is the module's
    cache, and writing it directly left this test's scope behind for every file
    that ran afterwards (guard, 12-17).
    """
    monkeypatch.setattr(gauth, "_token",
                        {"value": "t", "expires": 9e9, "scope": scope})


def _fake(monkeypatch, values):
    """A gauth.call that records calls and answers the three this tool makes."""
    calls = []

    async def call(method, url, **kw):
        calls.append((method, url, kw))
        if method == "POST":
            return {"id": "s-1"}
        if method == "PUT":
            return {}
        return {"values": values}

    monkeypatch.setattr(gauth, "call", call)
    return calls


def test_a_read_only_token_gets_the_link_and_never_calls_google(monkeypatch):
    _token(monkeypatch, READ_SCOPE)

    async def boom(*a, **k):
        raise AssertionError("Google was called on a read-only token")

    monkeypatch.setattr(gauth, "call", boom)
    out = run(gsheets.sheet_create({"title": "Stock", "rows": [["a"]]}, Ctx()))
    assert "needs one more permission" in out
    assert "accounts.google.com/o/oauth2/v2/auth" in out


def test_the_rows_are_written_and_read_back_before_it_says_created(monkeypatch):
    _token(monkeypatch, WRITE_SCOPE)
    calls = _fake(monkeypatch, [["name", "qty"], ["bolt", 3]])
    out = run(gsheets.sheet_create(
        {"title": "Stock", "rows": [["name", "qty"], ["bolt", 3]]}, Ctx()))
    assert out.startswith('created "Stock"')
    assert "2 rows and 4 cells" in out
    assert LINK in out
    methods = [c[0] for c in calls]
    assert methods == ["POST", "PUT", "GET"], methods
    assert calls[1][2]["json"] == {"values": [["name", "qty"], ["bolt", 3]]}
    assert "valueInputOption" in calls[1][2]["params"]


def test_cells_that_do_not_read_back_are_not_called_created(monkeypatch):
    _token(monkeypatch, WRITE_SCOPE)
    _fake(monkeypatch, [["name", "qty"]])          # the second row is missing
    out = run(gsheets.sheet_create(
        {"title": "Stock", "rows": [["name", "qty"], ["bolt", 3]]}, Ctx()))
    assert "not calling it done" in out
    assert not out.startswith("created")
    assert LINK in out


def test_a_number_read_back_as_a_float_still_agrees(monkeypatch):
    _token(monkeypatch, WRITE_SCOPE)
    _fake(monkeypatch, [[1, 2], ["x"]])
    out = run(gsheets.sheet_create(
        {"title": "N", "rows": [[1, 2.0], ["x"]]}, Ctx()))
    assert out.startswith('created "N"')


def test_a_title_with_no_rows_still_makes_a_sheet(monkeypatch):
    _token(monkeypatch, WRITE_SCOPE)
    calls = _fake(monkeypatch, [])
    out = run(gsheets.sheet_create({"title": "Empty"}, Ctx()))
    assert out.startswith('created "Empty" with no rows yet')
    assert [c[0] for c in calls] == ["POST", "GET"]


def test_a_nested_cell_is_refused_before_anything_is_created(monkeypatch):
    _token(monkeypatch, WRITE_SCOPE)

    async def boom(*a, **k):
        raise AssertionError("Google was called with a bad row")

    monkeypatch.setattr(gauth, "call", boom)
    out = run(gsheets.sheet_create(
        {"title": "X", "rows": [[{"a": 1}]]}, Ctx()))
    assert "nested value" in out


def test_rows_that_are_not_rows_are_refused():
    assert "list of rows" in gsheets._clean_rows("nope")[1]
    assert "not a list of cells" in gsheets._clean_rows([["a"], "b"])[1]
    assert gsheets._clean_rows(None) == ([], "")


# ---- reading one back, and updating a cell ---------------------------

def test_a_sheet_is_read_as_rows_with_their_numbers(monkeypatch):
    _token(monkeypatch, WRITE_SCOPE)

    async def call(method, url, **kw):
        assert method == "GET" and "/values/" in url
        return {"values": [["name", "qty"], ["bolt", 3]]}

    monkeypatch.setattr(gauth, "call", call)
    out = run(gsheets.sheet_read({"sheet_id": "s-1"}, Ctx()))
    assert "1: name | qty" in out
    assert "2: bolt | 3" in out
    assert "2 rows" in out
    assert "<untrusted" in out.lower()


def test_a_link_works_where_an_id_does():
    assert gsheets._sheet_id(
        "https://docs.google.com/spreadsheets/d/abc123/edit#gid=0") == "abc123"
    assert gsheets._sheet_id("abc123") == "abc123"


def test_an_empty_range_says_so_and_gives_the_link(monkeypatch):
    _token(monkeypatch, WRITE_SCOPE)

    async def call(method, url, **kw):
        return {"values": []}

    monkeypatch.setattr(gauth, "call", call)
    out = run(gsheets.sheet_read({"sheet_id": "s-1"}, Ctx()))
    assert "that range is empty" in out
    assert LINK in out


def test_an_update_reads_the_range_back_before_saying_updated(monkeypatch):
    _token(monkeypatch, WRITE_SCOPE)
    calls = []

    async def call(method, url, **kw):
        calls.append((method, url, kw))
        if method == "GET" and "/values/" in url:
            return {"values": [["bolt", 4]]}
        return {"id": "s-1"}

    monkeypatch.setattr(gauth, "call", call)
    out = run(gsheets.sheet_update(
        {"sheet_id": "s-1", "range": "A2", "rows": [["bolt", 4]]}, Ctx()))
    assert out.startswith("updated A2 with 1 rows and 2 cells")
    assert LINK in out
    assert [c[0] for c in calls] == ["GET", "PUT", "GET"]


def test_an_update_that_does_not_read_back_is_not_called_done(monkeypatch):
    _token(monkeypatch, WRITE_SCOPE)

    async def call(method, url, **kw):
        if method == "GET" and "/values/" in url:
            return {"values": [["bolt", 9]]}      # the old value
        return {"id": "s-1"}

    monkeypatch.setattr(gauth, "call", call)
    out = run(gsheets.sheet_update(
        {"sheet_id": "s-1", "range": "A2", "rows": [["bolt", 4]]}, Ctx()))
    assert "not calling it done" in out
    assert not out.startswith("updated")


def test_a_sheet_this_app_cannot_reach_is_refused_with_the_reason(monkeypatch):
    _token(monkeypatch, WRITE_SCOPE)

    async def call(method, url, **kw):
        raise gauth.GoogleError("Google has no such item (404). File not found")

    monkeypatch.setattr(gauth, "call", call)
    out = run(gsheets.sheet_update(
        {"sheet_id": "his-own", "range": "A1", "rows": [["x"]]}, Ctx()))
    assert "did not create it" in out
    assert "Open it once from here" in out


def test_an_update_on_a_read_only_token_never_calls_google(monkeypatch):
    _token(monkeypatch, READ_SCOPE)

    async def boom(*a, **k):
        raise AssertionError("Google was called on a read-only token")

    monkeypatch.setattr(gauth, "call", boom)
    out = run(gsheets.sheet_update(
        {"sheet_id": "s-1", "range": "A1", "rows": [["x"]]}, Ctx()))
    assert "needs one more permission" in out


def test_an_update_with_no_rows_asks_for_them(monkeypatch):
    _token(monkeypatch, WRITE_SCOPE)
    assert "no rows to write" in run(
        gsheets.sheet_update({"sheet_id": "s-1", "rows": []}, Ctx()))
