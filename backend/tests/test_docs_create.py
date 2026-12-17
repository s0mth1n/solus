"""Creating a Google Doc: the scope check first, the write second.

The failure this file exists to prevent is a write tool that calls Google on a
read-only token and hands him a 403 as if it were his fault. So the refusal is
tested before the happy path, and the refusal has to carry a link he can click.
"""
import asyncio
from types import SimpleNamespace

import pytest

from solus import gauth, gdocs, secrets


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


READ_SCOPE = ("https://www.googleapis.com/auth/documents.readonly "
              "https://www.googleapis.com/auth/drive.readonly")
WRITE_SCOPE = ("https://www.googleapis.com/auth/documents "
               "https://www.googleapis.com/auth/drive.file")


def _token(monkeypatch, scope):
    """A token for this test only.

    Through monkeypatch, not a bare assignment: gauth._token is the module's
    cache, and writing it directly left this test's scope behind for every file
    that ran afterwards (guard, 12-17).
    """
    monkeypatch.setattr(gauth, "_token",
                        {"value": "t", "expires": 9e9, "scope": scope})


def test_a_read_only_token_gets_the_link_and_not_a_403(monkeypatch):
    _token(monkeypatch, READ_SCOPE)
    out = run(gdocs.docs_create({"title": "Notes", "body": "hi"}, Ctx()))
    assert "needs one more permission" in out
    assert "accounts.google.com/o/oauth2/v2/auth" in out
    assert "send me the code" in out
    assert not gauth.can_write()


def test_no_client_id_yet_gets_the_setup_hint_not_a_broken_link(tmp_path):
    gauth.reset()
    secrets.configure(str(tmp_path / "empty"))
    out = run(gdocs.docs_create({"title": "Notes"}, Ctx()))
    assert "GOOGLE_CLIENT_ID" in out and "accounts.google.com" not in out


def test_a_write_token_creates_the_doc_and_returns_the_link(monkeypatch):
    _token(monkeypatch, WRITE_SCOPE)
    calls = []

    async def fake(method, url, params=None, json=None, headers=None,
                   expect=(200, 201, 204)):
        calls.append((method, url, json))
        if method == "POST" and url.endswith("/documents"):
            return {"documentId": "d-1"}
        if url.endswith(":batchUpdate"):
            return {"replies": []}
        return {"documentId": "d-1",
                "body": {"content": [{"paragraph": {"elements": [
                    {"textRun": {"content": "the whole body\n"}}]}}]}}

    monkeypatch.setattr(gdocs.gauth, "call", fake)
    out = run(gdocs.docs_create({"title": "Notes", "body": "the whole body"},
                                Ctx()))
    assert 'created "Notes"' in out
    assert "https://docs.google.com/document/d/d-1/edit" in out
    assert calls[1][1].endswith(":batchUpdate")
    assert calls[1][2]["requests"][0]["insertText"]["text"] == "the whole body"


def test_a_doc_whose_text_does_not_read_back_is_not_called_created(monkeypatch):
    _token(monkeypatch, WRITE_SCOPE)

    async def fake(method, url, params=None, json=None, headers=None,
                   expect=(200, 201, 204)):
        if method == "POST" and url.endswith("/documents"):
            return {"documentId": "d-1"}
        if url.endswith(":batchUpdate"):
            return {}
        return {"documentId": "d-1", "body": {"content": []}}

    monkeypatch.setattr(gdocs.gauth, "call", fake)
    out = run(gdocs.docs_create({"title": "Notes", "body": "lost words"},
                                Ctx()))
    assert "does not read back" in out
