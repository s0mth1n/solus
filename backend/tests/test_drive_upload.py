"""Putting a file he already has into Drive: a new file, never his file.

Two promises are tested here. It creates and never overwrites - no id, no
PATCH, no parents change ever leaves this path - and it reads the new file
back before saying it is there.
"""
import asyncio
from types import SimpleNamespace

import pytest

from solus import gauth, gdrive, secrets

READ_SCOPE = ("https://www.googleapis.com/auth/documents.readonly "
              "https://www.googleapis.com/auth/drive.readonly")
WRITE_SCOPE = ("https://www.googleapis.com/auth/documents "
               "https://www.googleapis.com/auth/drive.file")
LINK = "https://drive.google.com/file/d/f-1/view"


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


def _fake(monkeypatch, *, existing=(), size=None):
    """A gauth.call that answers the searches, the upload and the read-back."""
    calls = []
    sent = {"name": ""}

    async def call(method, url, **kw):
        calls.append((method, url, kw))
        if method == "GET" and url.rstrip("/").endswith("/files"):
            q = kw["params"]["q"]
            name = q.split("name = '")[1].split("'")[0]
            hit = [{"id": "old", "name": name} for n in existing if n == name]
            return {"files": hit}
        if method == "POST":
            import re
            body = kw.get("content") or b""
            m = re.search(rb'"name": "([^"]+)"', body)
            sent["name"] = m.group(1).decode() if m else ""
            return {"id": "f-1", "webViewLink": LINK}
        return {"id": "f-1", "name": sent["name"], "size": size,
                "webViewLink": LINK}

    monkeypatch.setattr(gauth, "call", call)
    return calls


def test_a_read_only_token_gets_the_link_and_never_calls_google(monkeypatch, tmp_path):
    _token(monkeypatch, READ_SCOPE)
    f = tmp_path / "notes.txt"
    f.write_text("hello")

    async def boom(*a, **k):
        raise AssertionError("Google was called on a read-only token")

    monkeypatch.setattr(gauth, "call", boom)
    out = run(gdrive.upload({"path": str(f)}, Ctx()))
    assert "needs one more permission" in out


def test_it_uploads_and_reads_the_new_file_back(monkeypatch, tmp_path):
    _token(monkeypatch, WRITE_SCOPE)
    f = tmp_path / "notes.txt"
    f.write_text("hello")
    calls = _fake(monkeypatch, size="5")
    out = run(gdrive.upload({"path": str(f)}, Ctx()))
    assert out.startswith('put "notes.txt" in Drive')
    assert LINK in out
    assert [c[0] for c in calls] == ["GET", "POST", "GET"], [c[0] for c in calls]


def test_it_never_sends_an_id_or_a_move(monkeypatch, tmp_path):
    _token(monkeypatch, WRITE_SCOPE)
    f = tmp_path / "notes.txt"
    f.write_text("hello")
    calls = _fake(monkeypatch, size="5")
    run(gdrive.upload({"path": str(f)}, Ctx()))
    for method, url, _kw in calls:
        assert method in ("GET", "POST"), method
        assert "uploadType=multipart" not in url or method == "POST"
    post = [c for c in calls if c[0] == "POST"][0]
    assert "upload/drive/v3/files" in post[1]
    assert "/f-1" not in post[1]


def test_a_taken_name_becomes_a_second_copy_and_says_so(monkeypatch, tmp_path):
    _token(monkeypatch, WRITE_SCOPE)
    f = tmp_path / "notes.txt"
    f.write_text("hello")
    calls = _fake(monkeypatch, existing=("notes.txt",), size="5")
    out = run(gdrive.upload({"path": str(f)}, Ctx()))
    assert "notes (2).txt" in out
    assert "nothing of yours was replaced" in out


def test_a_size_that_does_not_read_back_is_not_called_done(monkeypatch, tmp_path):
    _token(monkeypatch, WRITE_SCOPE)
    f = tmp_path / "notes.txt"
    f.write_text("hello")
    _fake(monkeypatch, size="999")
    out = run(gdrive.upload({"path": str(f)}, Ctx()))
    assert "size reads back as 999" in out
    assert "not calling it there" in out
    assert not out.startswith('put "')


def test_a_missing_file_says_so_without_calling_google(monkeypatch, tmp_path):
    _token(monkeypatch, WRITE_SCOPE)

    async def boom(*a, **k):
        raise AssertionError("Google was called for a file that is not there")

    monkeypatch.setattr(gauth, "call", boom)
    out = run(gdrive.upload({"path": str(tmp_path / "nope.txt")}, Ctx()))
    assert "there is no file at" in out


def test_an_empty_file_is_refused(tmp_path, monkeypatch):
    _token(monkeypatch, WRITE_SCOPE)
    f = tmp_path / "empty.txt"
    f.write_text("")
    assert "is empty" in run(gdrive.upload({"path": str(f)}, Ctx()))


def test_a_folder_that_is_not_there_is_named_not_invented(monkeypatch, tmp_path):
    _token(monkeypatch, WRITE_SCOPE)
    f = tmp_path / "notes.txt"
    f.write_text("hello")
    _fake(monkeypatch)
    out = run(gdrive.upload({"path": str(f), "folder": "Reports 2026"}, Ctx()))
    assert 'there is no folder called "Reports 2026"' in out


def test_a_multipart_body_carries_the_metadata_then_the_bytes(tmp_path):
    f = tmp_path / "a.bin"
    f.write_bytes(b"\x00\x01hi")
    body, ctype = gdrive._multipart({"name": "a.bin", "parents": ["root"]},
                                    b"\x00\x01hi", "application/octet-stream")
    assert ctype.startswith("multipart/related; boundary=")
    boundary = ctype.split("boundary=")[1]
    assert body.startswith(f"--{boundary}\r\n".encode())
    assert b'"name": "a.bin"' in body
    assert body.endswith(f"\r\n--{boundary}--\r\n".encode())
    assert b"\x00\x01hi" in body
