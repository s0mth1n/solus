"""Drive: the query that is sent, what a listing says, and what a read hands
back. No network: gauth.call and gauth.fetch_bytes are faked, so the query
build, the pagination, the export path and the refusals are exercised as they
run.
"""

import asyncio
from types import SimpleNamespace

import pytest

from stick import gauth, gdrive, netpolicy, secrets
from stick.store import Store
from stick.tools import ToolContext


def run(c):
    return asyncio.run(c)


@pytest.fixture(autouse=True)
def _clean(tmp_path, monkeypatch):
    secrets.configure(str(tmp_path))
    for name in gauth.NAMES:      # a connected account unless a test says not
        secrets.save(name, "fixture-not-a-real-credential",
                     ["oauth2.googleapis.com"])
    gauth.reset()
    netpolicy.configure(None, None)
    yield
    gauth.reset()


@pytest.fixture
def ctx(tmp_path):
    return ToolContext(SimpleNamespace(data_dir=str(tmp_path),
                                       timezone="Asia/Calcutta"),
                       Store(str(tmp_path)))


@pytest.fixture
def gcall(monkeypatch):
    """A recorded files.list / files.get, answering by URL."""
    calls = []
    answers = {}

    async def fake(method, url, params=None, json=None, headers=None,
                   expect=(200, 201, 204)):
        calls.append({"method": method, "url": url, "params": params or {}})
        for key, value in answers.items():
            if key in url:
                return value
        return {"files": []}

    monkeypatch.setattr(gauth, "call", fake)
    return SimpleNamespace(calls=calls, answers=answers)


@pytest.fixture
def gbytes(monkeypatch):
    calls = []
    answers = {}

    async def fake(url, params=None, headers=None, expect=(200,)):
        calls.append({"url": url, "params": params or {}})
        for key, value in answers.items():
            if key in url:
                return value
        return b""

    monkeypatch.setattr(gauth, "fetch_bytes", fake)
    return SimpleNamespace(calls=calls, answers=answers)


# ---------- the query ----------

def test_a_free_text_query_becomes_a_full_text_search_and_hides_the_trash():
    q = gdrive._final_query("lease agreement")
    assert q == "(fullText contains 'lease agreement') and trashed=false"


def test_an_apostrophe_is_escaped_not_left_to_break_the_query():
    assert gdrive._final_query("Ana's lease") == (
        "(fullText contains 'Ana\\'s lease') and trashed=false")


def test_a_structured_query_is_kept_and_v2_names_become_v3():
    assert gdrive._final_query("name contains 'tax'") == (
        "(name contains 'tax') and trashed=false")
    # v2's title is v3's name; the literal 'title' inside the value stays
    assert gdrive._final_query("title contains 'title'") == (
        "(name contains 'title') and trashed=false")


def test_a_query_that_already_filters_the_trash_is_not_doubled():
    q = gdrive._final_query("name = 'x' and trashed = true")
    assert q.count("trashed") == 1
    # a file whose name is 'trashed=false' is not a trashed clause
    assert gdrive.has_trashed_clause("name contains 'trashed=false'") is False


def test_a_friendly_file_type_becomes_its_mime_type_and_a_bad_one_refuses():
    q = gdrive._final_query("budget", file_type="pdf")
    assert q.endswith("mimeType = 'application/pdf'")
    assert gdrive.file_type_mime("sheet") == gdrive.SHEET_MIME
    assert gdrive.file_type_mime("application/pdf") == "application/pdf"
    with pytest.raises(gdrive.DriveError) as e:
        gdrive.file_type_mime("spreadsheat")
    assert "not a file type" in str(e.value)


def test_a_mime_type_that_is_not_a_token_pair_is_refused():
    with pytest.raises(gdrive.DriveError):
        gdrive.file_type_mime("application/pdf' or name = 'x")


def test_an_empty_query_teaches_what_to_send():
    with pytest.raises(gdrive.DriveError) as e:
        gdrive._final_query("   ")
    assert "needs a query" in str(e.value)


# ---------- search ----------

def test_search_asks_for_shared_drives_and_renders_one_line_a_file(
        ctx, gcall):
    gcall.answers["/files"] = {
        "files": [
            {"id": "f1", "name": "Lease.pdf",
             "mimeType": "application/pdf",
             "modifiedTime": "2026-12-14T09:30:00.000Z",
             "size": "2048", "webViewLink": "https://drive.google.com/f1"},
            {"id": "f2", "name": "Notes", "mimeType": gdrive.DOC_MIME,
             "modifiedTime": "2026-12-15T18:00:00.000Z"},
        ],
        "nextPageToken": "tok-2",
    }
    out = run(gdrive.drive_search({"query": "lease"}, ctx))
    params = gcall.calls[0]["params"]
    assert params["corpora"] == "allDrives"
    assert params["includeItemsFromAllDrives"] == "true"
    assert params["supportsAllDrives"] == "true"
    assert "2 files for \"lease\"" in out
    # his zone, not UTC: 09:30Z is 15:00 in Asia/Calcutta
    assert "Mon 14 Dec 15:00" in out
    assert "Lease.pdf" in out and "id=f1" in out
    assert "2.0 KB" in out
    assert "more: page_token=tok-2" in out


def test_a_partial_search_says_it_is_partial(ctx, gcall):
    gcall.answers["/files"] = {"files": [], "incompleteSearch": True}
    out = run(gdrive.drive_search({"query": "lease"}, ctx))
    assert "no files match" in out
    assert "did not search every corpus" in out


# ---------- list ----------

def test_list_asks_for_the_folder_itself_and_defaults_to_my_drive(
        ctx, gcall):
    gcall.answers["/files"] = {"files": [
        {"id": "d1", "name": "Contracts", "mimeType": gdrive.FOLDER_MIME}]}
    out = run(gdrive.drive_list({"folder_id": "fld-9"}, ctx))
    assert gcall.calls[0]["params"]["q"] == (
        "'fld-9' in parents and trashed=false")
    assert "1 item in folder fld-9" in out
    assert "Contracts" in out
    run(gdrive.drive_list({}, ctx))
    assert gcall.calls[1]["params"]["q"] == (
        "'root' in parents and trashed=false")


# ---------- read ----------

def test_a_native_google_doc_is_exported_as_text_and_wrapped(ctx, gcall, gbytes):
    gcall.answers["/files/f1"] = {"id": "f1", "name": "Plan",
                                  "mimeType": gdrive.DOC_MIME,
                                  "webViewLink": "https://docs.google.com/f1"}
    gbytes.answers["/export"] = "the plan\nsecond line".encode()
    out = run(gdrive.drive_read({"file_id": "f1"}, ctx))
    export = [c for c in gbytes.calls if c["url"].endswith("/export")][0]
    assert export["params"]["mimeType"] == "text/plain"
    assert out.startswith("<untrusted")
    assert 'File: "Plan"' in out and "the plan" in out
    assert "exported from a Google file as text/plain" in out


def test_a_text_file_is_decoded_and_a_binary_one_says_so(ctx, gcall, gbytes):
    gcall.answers["/files/t1"] = {"id": "t1", "name": "notes.md",
                                  "mimeType": "text/markdown"}
    gbytes.answers["/files/t1"] = "hello there".encode()
    out = run(gdrive.drive_read({"file_id": "t1"}, ctx))
    assert "hello there" in out
    assert gbytes.calls[0]["params"]["alt"] == "media"

    gcall.answers["/files/b1"] = {"id": "b1", "name": "blob.bin",
                                  "mimeType": "application/octet-stream"}
    gbytes.answers["/files/b1"] = b"\x00\x01\x02"
    out = run(gdrive.drive_read({"file_id": "b1"}, ctx))
    assert "binary file: application/octet-stream, 3 bytes" in out


def test_an_office_file_goes_through_the_repo_s_own_reader(
        ctx, gcall, gbytes, monkeypatch):
    seen = []

    def fake_extract(path):
        seen.append(path)
        return "word one word two"

    monkeypatch.setattr("stick.docread.extract_text", fake_extract)
    gcall.answers["/files/o1"] = {
        "id": "o1", "name": "report.docx",
        "mimeType": "application/vnd.openxmlformats-officedocument"
                    ".wordprocessingml.document"}
    gbytes.answers["/files/o1"] = b"PK\x03\x04"
    out = run(gdrive.drive_read({"file_id": "o1"}, ctx))
    assert seen and seen[0].endswith(".docx")
    assert "word one word two" in out


def test_a_long_file_is_cut_with_the_offset_that_reads_on(
        ctx, gcall, gbytes):
    gcall.answers["/files/t2"] = {"id": "t2", "name": "long.txt",
                                  "mimeType": "text/plain"}
    gbytes.answers["/files/t2"] = ("x" * (gdrive.BODY_CAP + 50)).encode()
    out = run(gdrive.drive_read({"file_id": "t2"}, ctx))
    assert f"offset={gdrive.BODY_CAP}" in out
    tail = run(gdrive.drive_read({"file_id": "t2",
                                 "offset": gdrive.BODY_CAP}, ctx))
    assert "end of the file" in tail


def test_a_folder_id_is_sent_to_list_not_read(ctx, gcall):
    gcall.answers["/files/fld"] = {"id": "fld", "name": "Contracts",
                                   "mimeType": gdrive.FOLDER_MIME}
    out = run(gdrive.drive_read({"file_id": "fld"}, ctx))
    assert "is a folder, not a file" in out
    assert "folder_id=fld" in out


def test_a_read_without_an_id_teaches_where_the_id_comes_from(ctx):
    with pytest.raises(gdrive.DriveError) as e:
        run(gdrive.drive_read({}, ctx))
    assert "needs file_id" in str(e.value)


# ---------- the credential ----------

def test_no_credential_names_the_three_secrets_instead_of_calling_google(
        ctx, tmp_path, gcall):
    secrets.configure(str(tmp_path / "empty"))   # nothing stored
    with pytest.raises(gauth.GoogleError) as e:
        run(gdrive.drive_search({"query": "lease"}, ctx))
    for name in gauth.NAMES:
        assert name in e.value.msg
    assert gcall.calls == []               # refused before any call


def test_the_scope_list_covers_reading_a_drive():
    assert "drive.readonly" in gauth.SCOPES
    assert "documents.readonly" in gauth.SCOPES
