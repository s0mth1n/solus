"""Two things the acceptance run found (12-16), in every Google lane:

1. A call that never answers must end the turn in words. mail_send sat 25
   seconds with no message, no error and no card; mail_search refused in
   under a second.
2. A missing credential is one plain sentence, never a raw
   "error: GoogleError: no secret named ...".

Both lanes (the front and a worker) reach Google through tools.run_tool, so
these tests drive the same path a turn does.
"""

import re
import asyncio
from types import SimpleNamespace

import pytest

from solus import gauth, secrets, tools
from solus.store import Store
from solus.tools import ToolContext, run_tool


def run(c):
    return asyncio.run(c)


@pytest.fixture(autouse=True)
def _clean(tmp_path):
    secrets.configure(str(tmp_path))
    gauth.reset()
    yield
    gauth.reset()


def connect(tmp_path):
    secrets.configure(str(tmp_path))
    for name in gauth.NAMES:
        secrets.save(name, "fixture-not-a-real-credential",
                     ["oauth2.googleapis.com"])
    gauth.reset()


@pytest.fixture
def ctx(tmp_path):
    return ToolContext(SimpleNamespace(data_dir=str(tmp_path),
                                       timezone="Asia/Calcutta"),
                       Store(str(tmp_path)))


class Hanging:
    """A Google that accepts the connection and never answers."""

    def __init__(self, *a, **kw):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, data=None):
        await asyncio.sleep(5)

    async def request(self, method, url, params=None, json=None,
                      headers=None, content=None):
        # content= is what production passes; a double that cannot accept it
        # raises TypeError instead of hanging, and a test that meant to prove
        # the deadline then proves nothing (main 12-16)
        await asyncio.sleep(5)


@pytest.fixture
def hanging(monkeypatch):
    monkeypatch.setattr(gauth, "DEADLINE", 0.05)
    monkeypatch.setattr(gauth.httpx, "AsyncClient", Hanging)


CALLS = {
    "mail_search": {"query": "in:inbox"},
    "mail_read": {"message_id": "m1"},
    "mail_send": {"to": "ana@example.com", "subject": "Rent",
                  "body": "I will pay on Friday."},
    "mail_draft": {"to": "ana@example.com", "subject": "Rent",
                   "body": "I will pay on Friday."},
    "calendar_list": {"time_min": "2026-12-17"},
    "calendar_manage": {"action": "create", "summary": "Dentist",
                        "start": "2026-12-17T15:00",
                        "end": "2026-12-17T16:00"},
    "drive_search": {"query": "lease"},
    "drive_read": {"file_id": "f1"},
    "drive_list": {"folder_id": "root"},
    "docs_read": {"document_id": "DOC1"},
    "docs_structure": {"document_id": "DOC1"},
}

# what a stalled call may say, by what the tool does
READ_WORDS = "nothing was read"
SEND_WORDS = "cannot tell whether the email went out"
DRAFT_WORDS = "the draft was not saved"
WRITE_WORDS = "may not have been applied"


# ---------- 1. the hang ----------

def test_the_deadline_is_a_few_seconds_not_a_minute():
    assert 0 < gauth.DEADLINE <= 15
    assert gauth.DOWNLOAD_DEADLINE >= gauth.DEADLINE


def test_a_hung_search_ends_the_turn_in_words(ctx, hanging, tmp_path):
    connect(tmp_path)
    out = run(run_tool("mail_search", CALLS["mail_search"], ctx))
    assert out.startswith("Google did not answer within")
    # the number is the timeout that actually fired; the invented "try again
    # in a minute" is gone (no-time-promises, 12-16)
    assert READ_WORDS in out and "Try again in a minute" not in out
    assert not re.search(r"(?i)moment|minute", out), out
    assert "GoogleError" not in out and not out.startswith("error:")


def test_a_hung_send_says_what_to_check_instead_of_claiming_it_did_not_go(
        ctx, hanging, tmp_path):
    connect(tmp_path)
    out = run(run_tool("mail_send", CALLS["mail_send"], ctx))
    assert SEND_WORDS in out and "Check Sent" in out
    # a send that was cut off may have gone out: it must not say otherwise
    assert "nothing was sent" not in out


def test_a_hung_draft_and_a_hung_calendar_write_have_their_own_words(
        ctx, hanging, tmp_path):
    connect(tmp_path)
    out = run(run_tool("mail_draft", CALLS["mail_draft"], ctx))
    assert DRAFT_WORDS in out
    out = run(run_tool("calendar_manage", CALLS["calendar_manage"], ctx))
    assert WRITE_WORDS in out and "Check the event" in out


def test_a_hung_read_in_drive_and_docs_says_nothing_was_read(
        ctx, hanging, tmp_path):
    connect(tmp_path)
    for name in ("drive_search", "drive_read", "drive_list", "docs_read",
                 "docs_structure", "calendar_list", "mail_read"):
        out = run(run_tool(name, CALLS[name], ctx))
        assert READ_WORDS in out, name


def test_a_hung_download_has_its_own_deadline(monkeypatch, ctx, tmp_path):
    connect(tmp_path)
    monkeypatch.setattr(gauth, "DOWNLOAD_DEADLINE", 0.05)
    monkeypatch.setattr(gauth.httpx, "AsyncClient", Hanging)

    async def meta(method, url, params=None, json=None, headers=None,
                   expect=(200, 201, 204)):
        return {"id": "f1", "name": "Plan", "mimeType": "application/pdf"}

    monkeypatch.setattr(gauth, "call", meta)
    out = run(run_tool("drive_read", {"file_id": "f1"}, ctx))
    assert "Google did not answer within" in out
    assert READ_WORDS in out


# ---------- 2. one plain sentence, never a raw error ----------

def test_every_google_tool_refuses_in_one_plain_sentence(ctx, tmp_path):
    secrets.configure(str(tmp_path / "empty"))     # nothing connected
    for name, args in CALLS.items():
        out = run(run_tool(name, args, ctx))
        assert not out.startswith("error:"), (name, out)
        assert "GoogleError" not in out, (name, out)
        assert "Google is not connected" in out, (name, out)
        for secret in gauth.NAMES:
            assert secret in out, (name, secret)
        assert out.count("Google is not connected") == 1


def test_the_refusal_names_the_hosts_and_the_scopes_once(ctx, tmp_path):
    secrets.configure(str(tmp_path / "empty"))
    out = run(run_tool("docs_read", {"document_id": "DOC1"}, ctx))
    assert "oauth2.googleapis.com" in out
    assert "docs.googleapis.com" in out
    assert "documents.readonly" in out


def test_a_google_refusal_from_inside_a_call_is_still_a_sentence(
        ctx, tmp_path, monkeypatch):
    """A 403 from Google reaches him as Google's own words, not as
    'error: GoogleError: ...'."""
    connect(tmp_path)

    async def refuse(method, url, params=None, json=None, headers=None,
                     expect=(200, 201, 204)):
        raise gauth.GoogleError("Google refused it (403): this grant does not "
                                "cover that. The token needs these scopes: "
                                + gauth.SCOPES)

    monkeypatch.setattr(gauth, "call", refuse)
    out = run(run_tool("mail_search", CALLS["mail_search"], ctx))
    assert out.startswith("Google refused it (403)")
    assert "GoogleError" not in out


def test_other_tool_failures_still_read_as_errors(ctx, tmp_path):
    """The Google mapping is narrow: a broken tool call is still an error the
    model can correct, not a sentence pretending nothing happened."""
    connect(tmp_path)
    out = run(run_tool("drive_search", {"query": "   "}, ctx))
    assert out.startswith("error:")
