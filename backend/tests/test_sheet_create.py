"""Creating a Google Sheet: write the rows, read them back, then say so.

The failure this file exists to prevent is a sheet reported as created when
its cells never landed. So the happy path checks the read-back, and a
read-back that disagrees is reported as not done rather than as done.
"""
import asyncio
from types import SimpleNamespace

import pytest

from solus import gauth, gsheets, secrets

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
        secrets.save(name, "v", ["oauth2.googleapis.com"])
    gauth.reset()
    yield
    gauth.reset()


class Ctx:
    cfg = SimpleNamespace(timezone="Asia/Calcutta", data_dir="/tmp")


def _token(scope):
    gauth._token = {"value": "t", "expires": 9e9, "scope": scope}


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
    _token(READ_SCOPE)

    async def boom(*a, **k):
        raise AssertionError("Google was called on a read-only token")

    monkeypatch.setattr(gauth, "call", boom)
    out = run(gsheets.sheet_create({"title": "Stock", "rows": [["a"]]}, Ctx()))
    assert "needs one more permission" in out
    assert "accounts.google.com/o/oauth2/v2/auth" in out


def test_the_rows_are_written_and_read_back_before_it_says_created(monkeypatch):
    _token(WRITE_SCOPE)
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
    _token(WRITE_SCOPE)
    _fake(monkeypatch, [["name", "qty"]])          # the second row is missing
    out = run(gsheets.sheet_create(
        {"title": "Stock", "rows": [["name", "qty"], ["bolt", 3]]}, Ctx()))
    assert "not calling it done" in out
    assert not out.startswith("created")
    assert LINK in out


def test_a_number_read_back_as_a_float_still_agrees(monkeypatch):
    _token(WRITE_SCOPE)
    _fake(monkeypatch, [[1, 2], ["x"]])
    out = run(gsheets.sheet_create(
        {"title": "N", "rows": [[1, 2.0], ["x"]]}, Ctx()))
    assert out.startswith('created "N"')


def test_a_title_with_no_rows_still_makes_a_sheet(monkeypatch):
    _token(WRITE_SCOPE)
    calls = _fake(monkeypatch, [])
    out = run(gsheets.sheet_create({"title": "Empty"}, Ctx()))
    assert out.startswith('created "Empty" with no rows yet')
    assert [c[0] for c in calls] == ["POST", "GET"]


def test_a_nested_cell_is_refused_before_anything_is_created(monkeypatch):
    _token(WRITE_SCOPE)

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
