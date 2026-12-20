"""A mail claim stands on the channel's own word, not on a request accepted.

Review 12-20: #289's defect, one door over. `mail_send` was in
verify.SEND_ACTS by name, and an audit row is ok for every result that is not
an error prefix - so gmail.mail_send's "Gmail accepted the request for Ana ...
I cannot confirm it went" wrote a successful row, and that row backed "I
emailed Ana". A man is told his mail went out on the strength of a request
Gmail accepted.

The fix is #289's shape: what backs the sentence is the act the send writes
for itself, only where the channel's own record has the message. Two floors,
named apart - Gmail gives back a message id and Sent has it (`send_confirmed`);
SMTP has no id at all, so `send_accepted` records the server's acceptance and
says `no-id` in the evidence. The floor for that channel, never an id it does
not have.
"""
import asyncio
from types import SimpleNamespace

import pytest

from solus import gauth, gmail, mail, secrets, verify
from solus.agent import Solus, _claim_backed
from solus.store import Store

CLAIM = "I emailed Ana the summary."
TRUTH = verify._TRUTH["send"]


@pytest.fixture(autouse=True)
def _connected(tmp_path):
    """Every Google tool checks the credential first (gauth.require), so these
    tests start connected and fake the call itself."""
    secrets.configure(str(tmp_path))
    for name in gauth.NAMES:
        secrets.save(name, "fixture-not-a-real-credential",
                     ["oauth2.googleapis.com"])
    gauth.reset()
    yield
    gauth.reset()


class _Google:
    """Answers the calls gmail.mail_send makes, in order."""

    def __init__(self, answers):
        self.answers = list(answers)

    async def __call__(self, method, url, params=None, json=None,
                       headers=None, expect=(200, 201, 204)):
        return self.answers.pop(0)


def _app(tmp_path, answers):
    store = Store(str(tmp_path))
    app = SimpleNamespace(store=store, _current_msg_id=41)
    ctx = SimpleNamespace(
        cfg=SimpleNamespace(timezone="Asia/Calcutta",
                            data_dir=str(tmp_path)),
        store=store, task_id=None)
    return app, ctx, store, _Google(answers)


def _acts(store):
    """The turn's record, read the way the front reads it: the acts, whether
    the record could be read, and the channels their evidence names."""
    real = SimpleNamespace(store=store)
    acts, recorded = Solus._front_acts(real, 41)
    return acts, recorded, Solus._front_channels(real, 41)


def _rows(store, action):
    return store.db.execute(
        "SELECT actor, action, detail FROM audit WHERE action=?",
        (action,)).fetchall()


ARGS = {"to": "ana@example.com", "subject": "Summary", "body": "the summary"}


# ------------------------------------------------------- the name is not it
def test_the_tool_name_alone_never_backs_a_mail_claim():
    """#289's hold, on this door: the row for a mail_send call is ok for every
    result that is not an error prefix, so the name is not evidence."""
    out, dropped, _e = verify.worker_result(CLAIM, acts={"mail_send"},
                                            recorded=True)
    assert out == TRUTH and dropped == ["send"], (out, dropped)


def test_the_second_claim_check_reads_the_act_too():
    """agent._claim_backed's message arm read the same rows and the same tool
    name, so it had the same hole. It reads the acts now."""
    assert not _claim_backed("message", {"mail_send"}, False)
    assert _claim_backed("message", {"send_confirmed"}, False)
    assert _claim_backed("message", {"send_accepted"}, False)


# ---------------------------------------------------------------- gmail
def test_a_send_gmail_never_confirmed_writes_no_act(tmp_path, monkeypatch):
    """The sentence is honest ("I cannot confirm it went"), so the record must
    not be more confident than the sentence."""
    app, ctx, store, google = _app(
        tmp_path, [{"id": "m9"}, {"id": "m9", "labels": ["DRAFT"]}])
    monkeypatch.setattr(gmail.gauth, "call", google)
    out = asyncio.run(gmail.mail_send(dict(ARGS), ctx, app))
    assert out.startswith("Gmail accepted the request for ana@example.com"), out
    acts, recorded, chans = _acts(store)
    assert recorded, "the turn's record could not be read"
    assert "send_confirmed" not in acts, acts
    got, dropped, _e = verify.worker_result(CLAIM, acts=acts, only=("send",),
                                            recorded=True, channels=chans)
    assert got == TRUTH and dropped == ["send"], (got, dropped)


def test_a_confirmed_gmail_send_writes_the_act_and_its_id(tmp_path,
                                                          monkeypatch):
    """The other direction, so the guard cannot pass by rewriting everything:
    Sent has the message, and the row carries the id it was checked with."""
    app, ctx, store, google = _app(
        tmp_path, [{"id": "m9"}, {"id": "m9", "labels": ["SENT"]}])
    monkeypatch.setattr(gmail.gauth, "call", google)
    out = asyncio.run(gmail.mail_send(dict(ARGS), ctx, app))
    assert out.startswith("sent to ana@example.com"), out
    acts, recorded, chans = _acts(store)
    assert recorded and "send_confirmed" in acts, acts
    rows = _rows(store, "send_confirmed")
    assert len(rows) == 1, rows
    assert rows[0]["actor"] == "front" and rows[0]["detail"].startswith(
        "msg=41 "), dict(rows[0])
    assert "gmail=m9" in rows[0]["detail"], rows[0]["detail"]
    got, dropped, _e = verify.worker_result(CLAIM, acts=acts, only=("send",),
                                            recorded=True, channels=chans)
    assert got == CLAIM and dropped == [], (got, dropped)


def test_a_confirmed_send_of_a_saved_draft_writes_the_act(tmp_path,
                                                          monkeypatch):
    """The draft route had its own return line and skipped the flag; it reads
    back too, and writes the same act."""
    app, ctx, store, google = _app(
        tmp_path, [{"id": "m9"}, {"id": "m9", "labels": ["SENT"]}])
    monkeypatch.setattr(gmail.gauth, "call", google)
    out = asyncio.run(gmail.mail_send({"draft_id": "d1"}, ctx, app))
    assert out.startswith("sent the saved draft"), out
    acts, recorded, chans = _acts(store)
    assert recorded and "send_confirmed" in acts, acts


# -------------------------------------------------------------- the mailbox
class _SMTP:
    """A server that takes every recipient and answers 250 afterwards."""

    refused = {}
    answered = (250, b"2.0.0 OK")

    def __init__(self, host, port, context=None):
        pass

    def login(self, user, password):
        return "OK", []

    def send_message(self, msg, to_addrs=None):
        return dict(self.refused)

    def noop(self):
        return self.answered

    def quit(self):
        pass


class _IMAP:
    def __init__(self, *a, **k):
        pass

    def login(self, *a):
        return "OK", []

    def select(self, folder, readonly=False):
        return "OK", [b"1"]

    def logout(self):
        return "BYE", []


def _mailbox(tmp_path, monkeypatch, refused=None):
    from solus import secrets as secrets_mod
    monkeypatch.setattr(secrets_mod, "_load",
                        lambda: {"MAILBOX_APP_PASSWORD":
                                 {"value": "app-password"}})
    monkeypatch.setattr(mail.smtplib, "SMTP_SSL", _SMTP)
    monkeypatch.setattr(mail.imaplib, "IMAP4_SSL", _IMAP)
    monkeypatch.setattr(_SMTP, "refused", refused or {})
    store = Store(str(tmp_path))
    cfg = SimpleNamespace(
        timezone="Asia/Calcutta", data_dir=str(tmp_path),
        mailbox={"imap_host": "imap.example.com", "user": "him@example.com",
                 "smtp_host": "smtp.example.com"})
    app = SimpleNamespace(store=store, _current_msg_id=41,
                          _mailbox_send_approved=True, cfg=cfg)
    ctx = SimpleNamespace(cfg=cfg, store=store, task_id=None)
    return app, ctx, store


MBOX = {"to": "her@example.com", "subject": "hi", "body": "hello"}


def test_a_mailbox_send_the_server_took_backs_the_claim(tmp_path,
                                                        monkeypatch):
    """No id exists on this channel, so the floor is the server's acceptance,
    and the row says so instead of pretending to be an id."""
    app, ctx, store = _mailbox(tmp_path, monkeypatch)
    out = asyncio.run(mail.mailbox_send(dict(MBOX), ctx, app))
    assert out.startswith("sent to her@example.com"), out
    acts, recorded, chans = _acts(store)
    assert recorded, "the turn's record could not be read"
    assert "send_accepted" in acts and "send_confirmed" not in acts, acts
    rows = _rows(store, "send_accepted")
    assert len(rows) == 1, rows
    detail = rows[0]["detail"]
    assert detail.startswith("msg=41 "), detail
    assert "smtp=250" in detail and "no-id" in detail, detail
    got, dropped, _e = verify.worker_result(CLAIM, acts=acts, only=("send",),
                                            recorded=True, channels=chans)
    assert got == CLAIM and dropped == [], (got, dropped)


def test_a_mailbox_send_the_server_refused_writes_no_act(tmp_path,
                                                         monkeypatch):
    """A recipient the server would not take is not a send to them, and the
    row must not say otherwise."""
    app, ctx, store = _mailbox(
        tmp_path, monkeypatch, refused={"her@example.com": (550, b"no user")})
    out = asyncio.run(mail.mailbox_send(dict(MBOX), ctx, app))
    assert out.startswith("error:"), out
    acts, recorded, chans = _acts(store)
    assert recorded and "send_accepted" not in acts, acts
    got, dropped, _e = verify.worker_result(CLAIM, acts=acts, only=("send",),
                                            recorded=True, channels=chans)
    assert got == TRUTH and dropped == ["send"], (got, dropped)


# --------------------------------------- the channel the sentence names
def test_an_acceptance_on_one_channel_cannot_back_another():
    """#307's hold: with `send_accepted` alone - an SMTP acceptance and nothing
    else - "Sent it to Suresh on WhatsApp." was backed. The act names its
    channel in the evidence; a sentence that names one needs the same."""
    claim = "I sent it to Suresh on WhatsApp."
    out, dropped, _e = verify.worker_result(claim, acts={"send_accepted"},
                                            recorded=True,
                                            channels={"mailbox"})
    assert out == TRUTH and dropped == ["send"], (out, dropped)
    kept, _d, _e = verify.worker_result(claim, acts={"send_accepted"},
                                        recorded=True,
                                        channels={"whatsapp"})
    assert kept == claim


def test_a_sentence_that_names_no_channel_is_backed_by_any_send():
    """The old rule where it is still true: no channel in the sentence, no
    channel to match."""
    text = "I emailed Ana the summary."
    out, _d, _e = verify.worker_result(text, acts={"send_accepted"},
                                       recorded=True, channels={"mailbox"})
    assert out == text


def test_the_dead_transport_names_are_gone():
    """`message_send`, `whatsapp_send` and `reply_send` named nothing in this
    tree - not a tool, not an audit action - and were the name-based backing
    this branch exists to remove."""
    assert verify.SEND_ACTS == frozenset({"send_confirmed", "send_accepted"})
    out, dropped, _e = verify.worker_result(CLAIM, acts={"message_send"},
                                            recorded=True)
    assert out == TRUTH and dropped == ["send"], (out, dropped)


def test_the_second_check_uses_the_channel_too():
    assert not _claim_backed("message", {"send_accepted"}, False,
                             "I sent it to Suresh on WhatsApp.", {"mailbox"})
    assert _claim_backed("message", {"send_accepted"}, False,
                         "I sent it to Suresh on WhatsApp.", {"whatsapp"})


def test_a_channel_word_is_a_verb_or_a_preposition_object():
    """A bare noun names no channel: "I sent Ana the text." is a Gmail send
    and must not be rewritten because "text" is also a transport. A verb or a
    preposition's object still names one."""
    for plain in ("I sent Ana the text.",
                  "I sent Ana the text of the lease.",
                  "I sent Ana the notes."):
        out, _d, _e = verify.worker_result(plain, acts={"send_confirmed"},
                                           recorded=True, channels={"gmail"})
        assert out == plain, (plain, out)
    assert verify.channels_named("I emailed Ana the summary.") == {"gmail",
                                                                   "mailbox"}
    assert verify.channels_named("I sent it to Suresh on WhatsApp.") == {
        "whatsapp"}
    assert verify.channels_named("I sent it by email.") == {"gmail", "mailbox"}
    assert verify.channels_named("I texted Ana.") == {"sms"}
