"""A read of his mailbox must not be able to change it, and a send must ask.

Both are properties of the code, not of the server's good behaviour, so both are
driven here against a fake IMAP that records every command it is handed.

The decode cases are the ones that break naive parsers: a part with no charset,
a part whose declared charset is a lie, base64 and quoted-printable bodies, an
html-only message, a nested multipart/alternative, and an RFC 2047 subject.
"""
import base64
import email.message

import pytest

from solus import mail


class _FakeIMAP:
    """Records every command; answers like a server that has one message."""

    def __init__(self, raw=b"", search_result=b"7"):
        self.commands = []
        self.raw = raw
        self.search_result = search_result
        self.selected = None

    def select(self, folder, readonly=False):
        self.selected = (folder, readonly)
        self.commands.append(("SELECT" if not readonly else "EXAMINE", folder))
        return "OK", [b"1"]

    def uid(self, command, *args):
        self.commands.append((command.upper(),) + tuple(str(a) for a in args))
        if command.upper() == "SEARCH":
            return "OK", [self.search_result]
        if command.upper() == "FETCH":
            return "OK", [(b"1 (UID 7 BODY[] {123}", self.raw), b")"]
        return "OK", []

    def login(self, user, password):
        self.commands.append(("LOGIN", user))
        return "OK", []

    def logout(self):
        self.commands.append(("LOGOUT",))
        return "BYE", []


def _raw(headers: str, body: str) -> bytes:
    return (headers + "\r\n" + body).encode()


def _account():
    return {"imap_host": "imap.example.com", "user": "him@example.com",
            "password": "app-password", "smtp_host": "smtp.example.com"}


def test_a_read_opens_read_only_and_never_sends_a_mutating_command():
    box = _FakeIMAP(raw=_raw("Subject: hi", "hello"))
    fake = box

    def factory(host, port, ssl_context=None):
        return fake

    with mail.Mailbox(_account(), imap_factory=factory) as mb:
        found = mb.search("ALL", limit=5)
        assert found and found[0]["subject"] == "hi", found
        mb.read("7")

    kinds = [c[0] for c in box.commands]
    # EXAMINE, not SELECT: the mailbox is opened so a compliant server refuses
    # to let anything be changed
    assert box.selected == ("INBOX", True), box.selected
    assert "SELECT" not in kinds, kinds
    # and no command that could change it was ever sent
    for bad in ("STORE", "COPY", "MOVE", "EXPUNGE", "APPEND", "DELETE"):
        assert bad not in kinds, (bad, kinds)
    # every fetch asked for PEEK
    fetches = [c for c in box.commands if c[0] == "FETCH"]
    assert fetches and all("PEEK" in " ".join(c) for c in fetches), fetches


def test_the_mutating_command_guard_refuses_at_the_source():
    with pytest.raises(mail.MailError):
        mail._check_command("STORE")
    with pytest.raises(mail.MailError):
        mail._check_command("expunge")
    mail._check_command("FETCH")          # and a read command passes


def test_a_send_asks_first_and_only_goes_after_the_approval():
    sent = []

    class _SMTP:
        def __init__(self, host, port, context=None):
            self.host = host

        def login(self, user, password):
            return "OK", []

        def send_message(self, msg, to_addrs=None):
            sent.append((msg["To"], msg["Subject"], to_addrs))

        def quit(self):
            pass

    mb = mail.Mailbox(_account(), smtp_factory=_SMTP)
    with pytest.raises(mail.MailError):
        mb.send(to="her@example.com", subject="s", body="b")   # no gate
    with pytest.raises(mail.MailError):
        mb.send(to="her@example.com", subject="s", body="b",
                approved=lambda: False)                        # denied
    assert sent == [], sent
    out = mb.send(to="her@example.com", subject="s", body="b",
                  approved=lambda: True)
    assert out["sent"] is True, out
    assert sent and sent[0][0] == "her@example.com", sent


# ------------------------------------------------------------------- decoding
def _multipart(*parts) -> bytes:
    msg = email.message.EmailMessage()
    msg["Subject"] = "=?utf-8?b?" + base64.b64encode(
        "Réunion à 9h".encode()).decode() + "?="
    msg["From"] = "=?utf-8?b?" + base64.b64encode(
        "Zoë <zoe@example.com>".encode()).decode() + "?="
    msg.set_content("plain fallback")
    for content, subtype in parts:
        msg.add_alternative(content, subtype=subtype)
    return msg.as_bytes()


def test_a_multipart_alternative_prefers_the_plain_part():
    raw = _multipart(("<p>html version</p>", "html"))
    out = mail.decode_message(raw)
    assert out["subject"] == "Réunion à 9h", out["subject"]
    assert out["from"] == ["zoe@example.com"], out["from"]
    assert "plain fallback" in out["body"], out["body"]


def test_an_encoded_word_with_no_address_in_it_is_not_a_sender():
    """The other side of the decode (12-19): a From that is only an encoded
    name, or two addresses in one word, names no one sender - it is dropped,
    never shown as the raw =?utf-8?...?= text he would be asked to reply to."""
    for word in ("=?utf-8?q?just_a_name?=",
                 "=?utf-8?q?a=40x.test=2C_b=40y.test?="):
        raw = ("Subject: hi\r\nFrom: %s\r\n\r\nbody" % word).encode()
        assert mail.decode_message(raw)["from"] == [], word


def test_an_html_only_message_is_reduced_to_text_not_dropped():
    raw = (b"Subject: receipt\r\nContent-Type: text/html; charset=utf-8\r\n"
           b"\r\n<p>Total: 42 &amp; tax</p><br>Thanks")
    out = mail.decode_message(raw)
    assert "Total: 42 & tax" in out["body"], out["body"]
    assert "Thanks" in out["body"], out["body"]
    assert "<p>" not in out["body"], out["body"]


def test_a_part_with_no_charset_is_latin1_not_utf8():
    raw = (b"Subject: no charset\r\nContent-Type: text/plain\r\n"
           b"Content-Transfer-Encoding: 8bit\r\n\r\n"
           + "café".encode("latin-1"))
    out = mail.decode_message(raw)
    assert out["body"] == "café", out["body"]


def test_a_part_whose_declared_charset_is_a_lie_still_decodes():
    # declared utf-8, actually latin-1: the strict decode fails and the chain
    # has to fall back rather than raise
    raw = (b"Subject: lying\r\nContent-Type: text/plain; charset=utf-8\r\n"
           b"Content-Transfer-Encoding: 8bit\r\n\r\n" + b"na\xefve")
    out = mail.decode_message(raw)
    assert "na" in out["body"] and out["body"].endswith(("ve", "ïve")), out["body"]


def test_base64_and_quoted_printable_bodies_decode():
    b64 = base64.b64encode("line one\nline two ünïcode".encode()).decode()
    raw = (b"Subject: b64\r\nContent-Type: text/plain; charset=utf-8\r\n"
           b"Content-Transfer-Encoding: base64\r\n\r\n" + b64.encode())
    assert "ünïcode" in mail.decode_message(raw)["body"]

    qp = (b"Subject: qp\r\nContent-Type: text/plain; charset=utf-8\r\n"
          b"Content-Transfer-Encoding: quoted-printable\r\n\r\n"
          b"a=3Db and =C3=BCber")
    body = mail.decode_message(qp)["body"]
    assert "a=b" in body and "über" in body, body


def test_an_attachment_is_named_not_dumped_into_the_body():
    msg = email.message.EmailMessage()
    msg["Subject"] = "with file"
    msg.set_content("see attached")
    msg.add_attachment(b"%PDF-1.4 not really", maintype="application",
                       subtype="pdf", filename="invoice.pdf")
    out = mail.decode_message(msg.as_bytes())
    assert out["attachments"] == ["invoice.pdf"], out["attachments"]
    assert "%PDF" not in out["body"], out["body"]
    assert "see attached" in out["body"], out["body"]


# ------------------------------------------------------- the wiring, end to end
def _cfg(host="imap.example.com", secret="MAILBOX_APP_PASSWORD"):
    class _Cfg:
        mailbox = {"imap_host": host, "user": "him@example.com",
                   "smtp_host": "smtp.example.com", "secret": secret,
                   # a password in the config must be IGNORED: the vault is the
                   # only place a credential is read from
                   "password": "from-config"}
    return _Cfg()


def test_the_three_tools_are_dispatchable_by_name():
    """A schema with no branch is a tool the model can be offered and cannot
    run; the registry is what makes that impossible, so the mailbox names must
    resolve to real functions in solus/mail.py."""
    from solus import tools
    names = {t["function"]["name"] for t in tools.mailbox_tools()}
    assert names == {"mailbox_search", "mailbox_read", "mailbox_send"}, names
    for name in names:
        impl = tools._IMPLS.get(name)
        assert impl is not None, name
        # the callable resolves the module function by name
        assert callable(impl), name
    assert tools.TOOLSETS["mailbox"] == names, tools.TOOLSETS["mailbox"]


def test_the_credential_comes_from_the_vault_not_the_config(monkeypatch):
    from solus import secrets as secrets_mod
    from solus import mail as mail_mod

    monkeypatch.setattr(secrets_mod, "_load",
                        lambda: {"MAILBOX_APP_PASSWORD":
                                 {"value": "app-password"}})
    account = mail_mod.account_for(_cfg())
    assert account["password"] == "app-password", account
    assert account["password"] != "from-config", account


def test_a_missing_vault_item_is_a_sentence_naming_the_item(monkeypatch):
    from solus import secrets as secrets_mod
    from solus import mail as mail_mod

    monkeypatch.setattr(secrets_mod, "_load", lambda: {})
    with pytest.raises(mail_mod.MailError) as exc:
        mail_mod.account_for(_cfg())
    assert "MAILBOX_APP_PASSWORD" in str(exc.value), str(exc.value)


def test_an_unconfigured_mailbox_says_what_to_add():
    from solus import mail as mail_mod
    with pytest.raises(mail_mod.MailError) as exc:
        mail_mod.account_for(_cfg(host=""))
    assert "mailbox:" in str(exc.value), str(exc.value)


def test_the_send_tool_refuses_without_the_card_and_goes_once_approved(
        monkeypatch):
    """The gate is in agent.py; the tool must be unable to send without it, and
    must clear the yes as it uses it so a second send needs its own card."""
    import asyncio
    from solus import secrets as secrets_mod
    from solus import mail as mail_mod

    monkeypatch.setattr(secrets_mod, "_load",
                        lambda: {"MAILBOX_APP_PASSWORD":
                                 {"value": "app-password"}})
    sent = []

    class _SMTP:
        def __init__(self, host, port, context=None):
            pass

        def login(self, user, password):
            return "OK", []

        def send_message(self, msg, to_addrs=None):
            sent.append(to_addrs)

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

    monkeypatch.setattr(mail_mod.imaplib, "IMAP4_SSL", _IMAP)
    monkeypatch.setattr(mail_mod.smtplib, "SMTP_SSL", _SMTP)

    class _App:
        cfg = _cfg()
        _mailbox_send_approved = False

    app = _App()
    args = {"to": "her@example.com", "subject": "hi", "body": "hello"}
    out = asyncio.run(mail_mod.mailbox_send(args, None, app))
    assert out.startswith("error:") and "approval" in out, out
    assert sent == [], sent

    app._mailbox_send_approved = True          # the card said yes
    out = asyncio.run(mail_mod.mailbox_send(args, None, app))
    assert out.startswith("sent to"), out
    assert sent == [["her@example.com"]], sent
    # one shot: the flag is spent
    assert app._mailbox_send_approved is False, app._mailbox_send_approved
