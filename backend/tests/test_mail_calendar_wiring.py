"""Mail and calendar are wired the way the rest of the repo is: a schema in a
named group, an entry in the registry, and a card before anything leaves.

The Google calls are faked; what is checked is the wiring and the gate.
"""

import asyncio
from types import SimpleNamespace

import pytest

from stick import agent as agent_mod
from stick import gauth, secrets, tools
from stick.store import Store
from stick.tools import ToolContext, filter_tools, run_tool, tool_allowed

Stick = agent_mod.Stick


def run(c):
    return asyncio.run(c)


@pytest.fixture(autouse=True)
def _connected(tmp_path):
    """The tools check the credential before they call Google
    (gauth.require), so the wiring tests start from a connected account and
    fake the call itself."""
    secrets.configure(str(tmp_path))
    for name in gauth.NAMES:
        secrets.save(name, "fixture-not-a-real-credential",
                     ["oauth2.googleapis.com"])
    gauth.reset()
    yield
    gauth.reset()


@pytest.fixture
def ctx(tmp_path):
    # every Google tool now checks the credential before any call
    # (stick/drive-docs, 12-16), so the wiring tests carry one: what they
    # check is the dispatch and the gate, not the setup refusal
    secrets.configure(str(tmp_path))
    for name in gauth.NAMES:
        secrets.save(name, "fixture-not-a-real-credential",
                     ["oauth2.googleapis.com"])
    gauth.reset()
    yield ToolContext(SimpleNamespace(data_dir=str(tmp_path),
                                      timezone="Asia/Calcutta"),
                      Store(str(tmp_path)))
    gauth.reset()


@pytest.fixture
def gcall(monkeypatch):
    calls = []

    async def fake(method, url, params=None, json=None, headers=None,
                   expect=(200, 201, 204)):
        calls.append((method, url, params, json))
        if url.endswith("/messages"):
            return {"messages": [{"id": "m1"}], "resultSizeEstimate": 1}
        if "/messages/m1" in url:
            return {"id": "m1", "threadId": "t1", "internalDate": "1734000000000",
                    "payload": {"headers": [
                        {"name": "From", "value": "Ana <a@x.com>"},
                        {"name": "Subject", "value": "Invoice"}]}}
        if url.endswith("/events"):
            return {"items": [{"id": "e1", "summary": "Standup",
                               "start": {"dateTime": "2026-12-17T09:30:00+05:30",
                                         "timeZone": "Asia/Calcutta"},
                               "end": {"dateTime": "2026-12-17T09:45:00+05:30",
                                       "timeZone": "Asia/Calcutta"}}]}
        return {"id": "sent-1"}
    monkeypatch.setattr(gauth, "call", fake)
    return calls


# ---------- registry ----------

def test_every_tool_has_a_schema_a_group_and_an_impl():
    # one Google surface, four rows: mail, calendar, Drive and Docs
    names = {t["function"]["name"] for t in tools.google_tools()}
    assert names == {"mail_search", "mail_read", "mail_send", "mail_draft",
                     "calendar_list", "calendar_freebusy", "calendar_manage",
                     "drive_search", "drive_read", "drive_list",
                     "docs_read", "docs_structure", "docs_create",
                     "google_connect",
                     "sheet_create", "sheet_read", "sheet_update",
                     "drive_upload"}
    for name in names:
        assert name in tools._IMPLS, name
        assert tools._toolset_of(name) in ("mail", "calendar", "drive",
                                           "docs", "sheets"), name
        assert name in tools._REQUIRED


def test_run_tool_dispatches_to_the_mail_module(ctx, gcall):
    out = run(run_tool("mail_search", {"query": "in:inbox"}, ctx))
    assert "1 message for \"in:inbox\"" in out
    assert gcall[0][1].endswith("/users/me/messages")


def test_run_tool_teaches_a_missing_required_argument(ctx):
    out = run(run_tool("mail_search", {}, ctx))
    assert "missing one required argument: query" in out


def test_the_groups_gate_the_tools(ctx):
    ctx.enabled_toolsets = {"files"}
    assert not tool_allowed("mail_search", ctx)
    assert not tool_allowed("calendar_list", ctx)
    ctx.enabled_toolsets = {"mail"}
    assert tool_allowed("mail_search", ctx)
    assert not tool_allowed("calendar_list", ctx)
    listed = {t["function"]["name"]
              for t in filter_tools(tools.google_tools(), ctx)}
    assert listed == {"mail_search", "mail_read", "mail_send", "mail_draft"}


def test_a_mail_turn_is_recognised():
    assert Stick and agent_mod._google_ask("check my gmail for the invoice")
    assert agent_mod._google_ask("any mail from Ana?")
    assert agent_mod._google_ask("what is on my calendar tomorrow")
    assert agent_mod._google_ask("move the dentist appointment")
    assert not agent_mod._google_ask("what is the weather")


# ---------- the card ----------

class Gate:
    """The bits of Stick the gate touches, and nothing else."""

    def __init__(self, grant=True, mode="smart"):
        self.cfg = SimpleNamespace(approval_mode=mode, data_dir="/tmp")
        self.grant = grant
        self.asked = []
        self.traced = []

    async def _ask_approval(self, task_id, text, key="", **kw):
        self.asked.append(text)
        return self.grant

    def trace(self, event, **kw):
        self.traced.append((event, kw))

    def _deny_why(self, task_id):
        return ""


def gate(name, args, grant=True, mode="smart"):
    g = Gate(grant=grant, mode=mode)
    out = run(Stick._google_gate(g, name, args, 7))
    return out, g


def test_a_send_is_shown_with_the_recipient_subject_and_body():
    out, g = gate("mail_send", {"to": "ana@example.com", "subject": "Invoice",
                                "body": "Here it is."})
    assert out == ""
    assert len(g.asked) == 1
    card = g.asked[0]
    assert "ana@example.com" in card and "Invoice" in card
    assert "Here it is." in card


def test_a_denied_send_does_not_go():
    out, g = gate("mail_send", {"to": "ana@example.com", "subject": "x",
                                "body": "y"}, grant=False)
    assert out.startswith("denied:")
    assert "nothing was sent" in out


def test_a_draft_is_not_carded():
    out, g = gate("mail_draft", {"to": "ana@example.com", "subject": "x",
                                 "body": "y"})
    assert out == "" and g.asked == []


def test_each_calendar_write_is_named_on_the_card():
    out, g = gate("calendar_manage", {"action": "delete", "event_id": "e1"})
    assert out == "" and "e1" in g.asked[0]
    out, g = gate("calendar_manage", {"action": "respond", "event_id": "e9",
                                      "response": "declined"})
    assert "e9" in g.asked[0] and "declined" in g.asked[0]
    out, g = gate("calendar_manage", {"action": "create", "summary": "Dentist",
                                      "start": "2026-12-17T15:00",
                                      "end": "2026-12-17T16:00",
                                      "attendees": ["ana@x.com"]})
    assert "Dentist" in g.asked[0] and "ana@x.com" in g.asked[0]


def test_a_move_says_the_end_moves_with_it():
    """A card that says only "start" hides the half he did not type: naming a
    new start moves the end too, to keep the length (12-20)."""
    out, g = gate("calendar_manage",
                  {"action": "update", "event_id": "e1",
                   "start": "2026-12-18T10:00"})
    assert out == ""
    assert "keeping its length" in g.asked[0], g.asked[0]

    out, g = gate("calendar_manage",
                  {"action": "update", "event_id": "e1",
                   "start": "2026-12-18T10:00",
                   "end": "2026-12-18T11:00"})
    assert "keeping its length" not in g.asked[0], g.asked[0]


def test_nothing_is_asked_when_approvals_are_off():
    out, g = gate("mail_send", {"to": "a@b.com", "subject": "x", "body": "y"},
                  mode="off")
    assert out == "" and g.asked == []


def test_the_consequential_set_covers_sends_and_writes(tmp_path):
    fake = SimpleNamespace(cfg=SimpleNamespace(data_dir=str(tmp_path)), mcp=None,
                           _CONSEQUENTIAL_PHONE=())
    assert Stick._is_consequential(fake, "mail_send", {})
    assert Stick._is_consequential(fake, "calendar_manage",
                                   {"action": "create"})
    assert not Stick._is_consequential(fake, "mail_search", {})
    assert not Stick._is_consequential(fake, "calendar_list", {})


# ---------- the no-mailbox refusal ----------

def test_a_mail_ask_is_refused_while_google_is_not_connected(tmp_path):
    secrets.configure(str(tmp_path / "empty"))
    assert agent_mod._mail_ask_no_inbox("check my gmail for the invoice")
    for name in gauth.NAMES:
        secrets.save(name, "fixture-not-a-real-credential",
                     ["oauth2.googleapis.com"])
    assert agent_mod._mail_ask_no_inbox("check my gmail for the invoice") is None


def test_the_card_says_whether_the_guests_are_emailed():
    """A CARD THAT STAYS SILENT ABOUT THE GUESTS WOULD BE THE LIE (main
    12-18): the default is no email, and the moment he asks for one the card
    has to say that another person is about to receive something."""
    out, g = gate("calendar_manage",
                  {"action": "create", "summary": "Dentist",
                   "start": "2026-12-17T15:00", "end": "2026-12-17T16:00",
                   "attendees": ["ana@x.com"]})
    assert "no email to the guests" in g.asked[0], g.asked[0]

    out, g = gate("calendar_manage",
                  {"action": "create", "summary": "Dentist",
                   "start": "2026-12-17T15:00", "end": "2026-12-17T16:00",
                   "attendees": ["ana@x.com"], "notify": "all"})
    assert "and email the guests" in g.asked[0], g.asked[0]
    assert "no email" not in g.asked[0], g.asked[0]

    out, g = gate("calendar_manage", {"action": "delete", "event_id": "e1"})
    assert "no email to the guests" in g.asked[0], g.asked[0]

    out, g = gate("calendar_manage", {"action": "delete", "event_id": "e1",
                                      "notify": "all"})
    assert "and email the guests" in g.asked[0], g.asked[0]

    # a create with nobody to invite says nothing about email
    out, g = gate("calendar_manage",
                  {"action": "create", "summary": "Dentist",
                   "start": "2026-12-17T15:00", "end": "2026-12-17T16:00"})
    assert "email" not in g.asked[0], g.asked[0]


def test_the_card_says_which_part_of_a_series_changes():
    """A card that says "delete the event series1" is not an approvable
    sentence when series1 is a weekly series (12-19)."""
    out, g = gate("calendar_manage", {"action": "delete",
                                      "event_id": "series1",
                                      "scope": "following"})
    assert "this and every later one" in g.asked[0], g.asked[0]
    out, g = gate("calendar_manage", {"action": "update",
                                      "event_id": "series1", "scope": "one",
                                      "summary": "x"})
    assert "this occurrence" in g.asked[0], g.asked[0]
    out, g = gate("calendar_manage", {"action": "delete", "event_id": "e1"})
    assert "series" not in g.asked[0], g.asked[0]
