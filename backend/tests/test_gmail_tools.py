"""Gmail tools: search, read, compose, send, draft.

The Google call is faked, so what is exercised is our own shaping: the search
lines, the body decode and its untrusted wrapper, the MIME that goes out, and
the reply threading.
"""

import asyncio
import base64
from email import message_from_bytes
from email.policy import default as default_policy
from types import SimpleNamespace

import pytest

from solus import gauth, gmail, secrets


def run(c):
    return asyncio.run(c)


@pytest.fixture(autouse=True)
def _connected(tmp_path):
    """Every tool checks the credential before it calls Google
    (gauth.require), so these tests start from a connected account and fake
    the call itself."""
    secrets.configure(str(tmp_path))
    for name in gauth.NAMES:
        secrets.save(name, "fixture-not-a-real-credential",
                     ["oauth2.googleapis.com"])
    gauth.reset()
    yield
    gauth.reset()


class Ctx:
    def __init__(self, tz="Asia/Calcutta"):
        self.cfg = SimpleNamespace(timezone=tz, data_dir="/tmp")


class Recorder:
    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = []

    async def __call__(self, method, url, params=None, json=None,
                       headers=None, expect=(200, 201, 204)):
        self.calls.append({"method": method, "url": url, "params": params,
                           "json": json})
        if not self.answers:
            raise AssertionError(f"unexpected call {method} {url}")
        return self.answers.pop(0)


@pytest.fixture
def rec(monkeypatch):
    def install(answers):
        r = Recorder(answers)
        monkeypatch.setattr(gmail.gauth, "call", r)
        return r
    return install


def meta(mid, frm="Ana <ana@example.com>", subj="Invoice", date="x",
         thread="t1", internal="1734000000000"):
    return {"id": mid, "threadId": thread, "internalDate": internal,
            "payload": {"headers": [{"name": "From", "value": frm},
                                    {"name": "Subject", "value": subj},
                                    {"name": "Date", "value": date}]}}


def full(body="hello there", html=None, atts=(), labels=("INBOX",)):
    parts = [{"mimeType": "text/plain",
              "body": {"data": base64.urlsafe_b64encode(
                  body.encode()).decode()}}]
    if html is not None:
        parts = [{"mimeType": "text/html",
                  "body": {"data": base64.urlsafe_b64encode(
                      html.encode()).decode()}}]
    for name in atts:
        parts.append({"mimeType": "application/pdf", "filename": name,
                      "body": {"size": 1234, "attachmentId": "a1"}})
    return {"id": "m1", "threadId": "t1", "labels": list(labels),
            "snippet": "snippet",
            "payload": {"mimeType": "multipart/mixed",
                        "headers": [{"name": "From", "value": "Ana <a@x.com>"},
                                    {"name": "To", "value": "me@x.com"},
                                    {"name": "Subject", "value": "Invoice"},
                                    {"name": "Date",
                                     "value": "Tue, 10 Dec 2026 09:00:00 +0000"},
                                    {"name": "Message-ID",
                                     "value": "<orig@mail>"}],
                        "parts": parts}}


# ---------- search ----------

def test_search_lists_one_line_per_message_in_his_zone(rec):
    r = rec([{"messages": [{"id": "m1"}, {"id": "m2"}],
              "resultSizeEstimate": 40},
             meta("m1", frm="Ana <ana@example.com>", subj="Invoice 42"),
             meta("m2", frm="Bank <no-reply@bank.com>", subj="Statement")])
    out = run(gmail.mail_search({"query": "newer_than:7d", "limit": 2}, Ctx()))
    assert out.splitlines()[0].startswith('2 messages for "newer_than:7d"')
    assert "about 40 match" in out
    assert "Ana <ana@example.com> | Invoice 42 | id=m1 thread=t1" in out
    # 1734000000000 ms is 2024-12-12T10:40Z -> 16:10 in Asia/Calcutta
    assert "Thu 12 Dec 16:10" in out
    assert r.calls[0]["params"] == {"q": "newer_than:7d", "maxResults": 2}
    assert r.calls[1]["params"]["format"] == "metadata"


def test_search_reports_more_pages(rec):
    rec([{"messages": [{"id": "m1"}], "nextPageToken": "PAGE2"},
         meta("m1")])
    out = run(gmail.mail_search({"query": "in:inbox"}, Ctx()))
    assert "page_token=PAGE2" in out


def test_search_with_no_matches_says_so(rec):
    rec([{"resultSizeEstimate": 0}])
    assert run(gmail.mail_search({"query": "from:nobody"}, Ctx())) == \
        'no messages match "from:nobody"'


def test_search_needs_a_query():
    with pytest.raises(gmail.MailError) as e:
        run(gmail.mail_search({}, Ctx()))
    assert "query" in str(e.value)


def test_search_limit_is_capped(rec):
    r = rec([{"messages": []}])
    run(gmail.mail_search({"query": "x", "limit": 500}, Ctx()))
    assert r.calls[0]["params"]["maxResults"] == gmail.LIST_CAP


# ---------- read ----------

def test_read_returns_headers_and_body_as_untrusted(rec):
    rec([full("hello there")])
    out = run(gmail.mail_read({"message_id": "m1"}, Ctx()))
    assert out.startswith("<untrusted")
    assert "From: Ana <a@x.com>" in out
    assert "Subject: Invoice" in out
    assert "hello there" in out
    assert "gmail message m1" in out


def test_read_names_the_attachments(rec):
    rec([full("body", atts=("invoice.pdf",))])
    out = run(gmail.mail_read({"message_id": "m1"}, Ctx()))
    assert "Attachments: 1. invoice.pdf (1234 bytes)" in out


def test_read_keeps_paragraph_breaks_from_html(rec):
    rec([full(html="<div>First line</div><div>Second line</div>")])
    out = run(gmail.mail_read({"message_id": "m1"}, Ctx()))
    assert "First line\nSecond line" in out
    assert "no plain-text part" in out


def test_read_cuts_a_long_body_and_says_how_much_is_left(rec):
    rec([full("x" * (gmail.BODY_CAP + 500))])
    out = run(gmail.mail_read({"message_id": "m1"}, Ctx()))
    assert "500 more characters" in out


def test_read_needs_an_id():
    with pytest.raises(gmail.MailError):
        run(gmail.mail_read({}, Ctx()))


def test_a_mislabelled_charset_is_read_as_utf8():
    raw = "₹1,200 due".encode()
    part = {"mimeType": "text/plain",
            "headers": [{"name": "Content-Type",
                         "value": 'text/plain; charset="iso-8859-1"'}],
            "body": {"data": base64.urlsafe_b64encode(raw).decode()}}
    assert gmail._part_text(part) == "₹1,200 due"


def test_unpadded_base64url_decodes():
    assert gmail._b64url(base64.urlsafe_b64encode(b"ab").decode().rstrip("=")) \
        == b"ab"


# ---------- compose ----------

def test_the_raw_message_carries_both_parts_and_the_headers():
    raw = gmail.build_raw(to="ana@example.com", subject="Hi",
                          body="one\ntwo", cc="bob@example.com",
                          in_reply_to="<orig@mail>",
                          references="<a@m> <orig@mail>")
    msg = message_from_bytes(base64.urlsafe_b64decode(raw),
                             policy=default_policy)
    assert msg["To"] == "ana@example.com"
    assert msg["Cc"] == "bob@example.com"
    assert msg["Subject"] == "Hi"
    assert msg["In-Reply-To"] == "<orig@mail>"
    assert msg["References"] == "<a@m> <orig@mail>"
    types = [p.get_content_type() for p in msg.walk()]
    assert "text/plain" in types and "text/html" in types
    assert "one" in msg.get_body(("plain",)).get_content()


def test_a_reply_takes_subject_threading_and_recipient_from_the_original(rec):
    rec([{"id": "m1", "threadId": "t9",
          "payload": {"headers": [
              {"name": "Message-ID", "value": "<orig@mail>"},
              {"name": "References", "value": "<a@m>"},
              {"name": "Subject", "value": "Invoice"},
              {"name": "From", "value": "Ana <ana@example.com>"}]}}])
    raw, to, subject, thread = run(
        gmail._compose({"reply_to": "m1", "body": "thanks"}, Ctx()))
    assert to == "Ana <ana@example.com>"
    assert subject == "Re: Invoice"
    assert thread == "t9"
    msg = message_from_bytes(base64.urlsafe_b64decode(raw))
    assert msg["In-Reply-To"] == "<orig@mail>"
    assert msg["References"] == "<a@m> <orig@mail>"


def test_an_existing_re_prefix_is_not_doubled():
    assert gmail._reply_subject("Re: Invoice", "<x>") == "Re: Invoice"
    assert gmail._reply_subject("Invoice", "<x>") == "Re: Invoice"
    assert gmail._reply_subject("Invoice", "") == "Invoice"


def test_compose_refuses_a_non_address():
    with pytest.raises(gmail.MailError) as e:
        run(gmail._compose({"to": "Ana", "subject": "x", "body": "y"}, Ctx()))
    assert "not an email address" in str(e.value)


def test_compose_refuses_an_empty_body():
    with pytest.raises(gmail.MailError):
        run(gmail._compose({"to": "a@b.com", "subject": "x", "body": "  "},
                           Ctx()))


# ---------- send and draft ----------

def test_send_posts_the_raw_message(rec):
    r = rec([{"id": "sent-1"}, {"id": "sent-1", "labels": ["SENT"]}])
    out = run(gmail.mail_send({"to": "ana@example.com", "subject": "Hi",
                               "body": "hello"}, Ctx()))
    assert "sent to ana@example.com" in out and "sent-1" in out
    call = r.calls[0]
    assert call["method"] == "POST"
    assert call["url"].endswith("/messages/send")
    msg = message_from_bytes(base64.urlsafe_b64decode(call["json"]["raw"]))
    assert msg["To"] == "ana@example.com"


def test_draft_posts_to_drafts_and_says_nothing_was_sent(rec):
    r = rec([{"id": "d-1"}, {"id": "d-1"}])
    out = run(gmail.mail_draft({"to": "ana@example.com", "subject": "Hi",
                                "body": "hello"}, Ctx()))
    assert "draft saved" in out and "Nothing was sent" in out
    assert r.calls[0]["url"].endswith("/drafts")


def test_a_reply_send_carries_the_thread_id(rec):
    r = rec([{"id": "m1", "threadId": "t9",
              "payload": {"headers": [
                  {"name": "Message-ID", "value": "<orig@mail>"},
                  {"name": "Subject", "value": "Invoice"},
                  {"name": "From", "value": "ana@example.com"}]}},
             {"id": "sent-2"},
             {"id": "sent-2", "labels": ["SENT"]}])
    run(gmail.mail_send({"reply_to": "m1", "body": "thanks"}, Ctx()))
    sent = [c for c in r.calls if c["url"].endswith("/messages/send")][-1]
    assert sent["json"]["threadId"] == "t9"


# ---------- status ----------

def test_status_names_the_secrets_when_none_are_stored(tmp_path, monkeypatch):
    from solus import gauth, secrets
    secrets.configure(str(tmp_path / "empty"))
    text = run(gmail.status())
    assert "GOOGLE_CLIENT_ID" in text and "GOOGLE_REFRESH_TOKEN" in text


def test_status_reports_the_account(rec, tmp_path):
    from solus import gauth, secrets
    secrets.configure(str(tmp_path))
    for name in gauth.NAMES:
        secrets.save(name, "fixture-not-a-real-credential",
                     ["oauth2.googleapis.com"])
    rec([{"emailAddress": "owner@example.invalid", "messagesTotal": 1200}])
    assert "owner@example.invalid" in run(gmail.status())


# ---------- draft, then send the draft, then verify ----------

def test_a_draft_is_read_back_before_it_is_called_saved(rec):
    r = rec([{"id": "d1"}, {"id": "d1"}])
    out = run(gmail.mail_draft({"to": "ana@example.com", "subject": "Hi",
                                "body": "hello"}, Ctx()))
    assert "draft id d1" in out and "reads back from Drafts" in out
    assert r.calls[1]["method"] == "GET"
    assert r.calls[1]["url"].endswith("/drafts/d1")


def test_a_draft_that_does_not_read_back_is_not_called_saved(rec):
    rec([{"id": "d1"}, {}])
    out = run(gmail.mail_draft({"to": "ana@example.com", "subject": "Hi",
                                "body": "hello"}, Ctx()))
    assert "does not list it" in out


def test_send_with_a_draft_id_sends_that_draft(rec):
    """The draft he was shown is the message that goes, so the send posts to
    drafts/send with the id rather than composing the args again."""
    r = rec([{"id": "m9"}, {"id": "m9", "labels": ["SENT"]}])
    out = run(gmail.mail_send({"draft_id": "d1", "body": "ignored"}, Ctx()))
    assert r.calls[0]["url"].endswith("/drafts/send")
    assert r.calls[0]["json"] == {"id": "d1"}
    assert "message id m9" in out and "Verified: it is in Sent" in out


def test_a_send_that_is_not_in_sent_says_so(rec):
    rec([{"id": "m9"}, {"id": "m9", "labels": ["DRAFT"]}])
    out = run(gmail.mail_send({"to": "a@b.com", "subject": "s",
                               "body": "b"}, Ctx()))
    assert "not in Sent" in out and "check Gmail" in out


def test_a_send_whose_read_back_fails_is_not_called_verified(
        rec, monkeypatch):
    class Boom:
        def __init__(self, first):
            self.first = first
            self.n = 0

        async def __call__(self, *a, **k):
            self.n += 1
            if self.n == 1:
                return self.first
            raise gmail.gauth.GoogleError("backend said no")
    monkeypatch.setattr(gmail.gauth, "call", Boom({"id": "m9"}))
    out = run(gmail.mail_send({"to": "a@b.com", "subject": "s",
                               "body": "b"}, Ctx()))
    # THE SENTENCE'S OWN CLAUSE NOW STARTS AFTER A FULL STOP (12-19): it leads
    # with what Gmail did, not with "sent".
    assert "Reading it back failed" in out and "check Sent" in out
    assert not out.startswith("sent to"), out


def test_a_send_the_provider_did_not_confirm_does_not_lead_with_sent(rec):
    """The result word waits for the check (12-19).

    This line used to start "sent to ana@example.com" and then append a
    verdict saying it could not confirm the message went. Gmail accepted the
    request; Sent does not have it.
    """
    rec([{"id": "sent-1"}, {"id": "sent-1", "labels": ["DRAFT"]}])
    out = run(gmail.mail_send({"to": "ana@example.com", "subject": "Hi",
                               "body": "hello"}, Ctx()))
    assert not out.startswith("sent to"), out
    assert out.startswith("Gmail accepted the request for ana@example.com"), out
    assert "cannot confirm it went" in out and "not in Sent" in out, out


def test_a_send_with_no_message_id_does_not_lead_with_sent(rec):
    rec([{"id": ""}, {"id": ""}])
    out = run(gmail.mail_send({"to": "ana@example.com", "subject": "Hi",
                               "body": "hello"}, Ctx()))
    assert not out.startswith("sent to"), out
    assert "cannot confirm it went" in out and "no message id" in out, out


def test_a_send_that_is_in_sent_still_says_sent(rec):
    rec([{"id": "sent-1"}, {"id": "sent-1", "labels": ["SENT"]}])
    out = run(gmail.mail_send({"to": "ana@example.com", "subject": "Hi",
                               "body": "hello"}, Ctx()))
    assert out.startswith("sent to ana@example.com"), out
    assert "Verified: it is in Sent" in out, out
