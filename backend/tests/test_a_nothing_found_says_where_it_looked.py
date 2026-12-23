"""An empty search says where it looked (#4 Grounding, "an honest no").

"nothing matched." named neither the mailbox nor the search, so a reader could
not tell an empty inbox from a query that could never match - and the model
filled that gap with a guess about which one it was. The answer now carries
the account, the criteria as they went to the server, and how many of the
newest messages were looked at.
"""
import asyncio

from stick import mail


class _FakeIMAP:
    def __init__(self, search_result=b""):
        self.search_result = search_result
        self.commands = []

    def select(self, folder, readonly=False):
        self.commands.append(("EXAMINE" if readonly else "SELECT", folder))
        return "OK", [b"1"]

    def uid(self, command, *args):
        self.commands.append((command.upper(),) + tuple(str(a) for a in args))
        return "OK", [self.search_result]

    def login(self, user, password):
        return "OK", []

    def logout(self):
        return "BYE", []


_REAL_MAILBOX = mail.Mailbox


class _Ctx:
    cfg = type("C", (), {"mailbox": {}})()


ACCOUNT = {"imap_host": "imap.example.com", "user": "him@example.com",
           "password": "app-password"}


def _search(monkeypatch, fake, args):
    """The real Mailbox, driven against the fake connection."""
    monkeypatch.setattr(mail, "account_for", lambda cfg: dict(ACCOUNT))
    monkeypatch.setattr(
        mail, "Mailbox",
        lambda account: _REAL_MAILBOX(
            account, imap_factory=lambda *a, **k: fake))
    return asyncio.run(mail.mailbox_search(args, _Ctx()))


def test_an_empty_search_names_the_account_the_criteria_and_the_depth(
        monkeypatch):
    out = _search(monkeypatch, _FakeIMAP(), {"query": "invoice", "limit": 5})
    assert "nothing matched in him@example.com" in out, out
    assert "folder INBOX" in out, out
    assert "'invoice'" in out, out
    assert "the whole folder was searched" in out, out
    # no depth is claimed: the server searched the folder, the limit only
    # trims matches afterwards, and on a miss it never applied at all
    assert "newest" not in out, out
    assert "5 message" not in out, out
    assert "Nothing was moved, marked or deleted" in out, out


def test_no_query_says_no_search_term_not_the_protocols_word(monkeypatch):
    """With no query the criteria default to IMAP's ALL, and "searched for
    'ALL'" is the server's word in his sentence."""
    out = _search(monkeypatch, _FakeIMAP(), {})
    assert "no search term" in out, out
    assert "'ALL'" not in out, out
    assert "Nothing was moved, marked or deleted" in out, out


def test_the_search_still_reads_and_never_mutates(monkeypatch):
    fake = _FakeIMAP()
    _search(monkeypatch, fake, {"query": "invoice", "limit": 5})
    kinds = [c[0] for c in fake.commands]
    assert "EXAMINE" in kinds, kinds
    assert "SELECT" not in kinds, kinds
    assert not any(k in ("STORE", "COPY", "MOVE", "EXPUNGE", "DELETE")
                   for k in kinds), kinds


def test_a_search_that_found_something_is_unchanged(monkeypatch):
    fake = _FakeIMAP(search_result=b"7")
    fake.raw = b"Subject: hi\r\n\r\nhello"
    out = _search(monkeypatch, fake, {"query": "ALL", "limit": 5})
    assert "nothing matched" not in out, out
