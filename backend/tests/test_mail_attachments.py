"""Mail files: a file inside a message is saved into his folder, and a file
he has goes out with his mail.

The Google calls are faked, so what is exercised is our own behaviour: the
numbering mail_read prints, the name a sender cannot use to leave the folder,
the caps, the path guards a send goes through before anything is composed, and
the bytes that actually leave.
"""

import asyncio
import base64
import json
import os
from email import message_from_bytes
from email.policy import default as default_policy
from types import SimpleNamespace

import pytest

from solus import gauth, gmail, secrets, tools
from solus.store import Store
from solus.tools import ToolContext


def run(c):
    return asyncio.run(c)


@pytest.fixture(autouse=True)
def _connected(tmp_path, monkeypatch):
    """A connected account, and a workspace root inside the test's own
    folder: a save lands in his Downloads folder, so the folder has to be one
    the test can look in."""
    secrets.configure(str(tmp_path))
    for name in gauth.NAMES:
        secrets.save(name, "fixture-not-a-real-credential",
                     ["oauth2.googleapis.com"])
    gauth.reset()
    monkeypatch.setenv("SOLUS_WORKSPACE_ROOT", str(tmp_path / "ws"))
    yield
    gauth.reset()


class Ctx:
    """The two things a mail tool reads off the context: his zone and where
    his own files live."""

    def __init__(self, root):
        self.data_dir = str(root)
        self.cfg = SimpleNamespace(timezone="Asia/Calcutta",
                                   data_dir=str(root))

    def data_path(self, *parts):
        return os.path.join(self.data_dir, *parts)


def message(files, mid="m1"):
    """A message whose payload carries one part per file: (name, id, size)."""
    parts = [{"mimeType": "text/plain",
              "body": {"data": base64.urlsafe_b64encode(b"the body").decode()}}]
    for name, aid, size in files:
        parts.append({"mimeType": "application/pdf", "filename": name,
                      "body": {"size": size, "attachmentId": aid}})
    return {"id": mid, "threadId": "t1", "labels": ["INBOX"],
            "snippet": "snippet",
            "payload": {"mimeType": "multipart/mixed", "parts": parts}}


def fake_google(monkeypatch, msg, content=b"", calls=None, fetched=None):
    async def call(method, url, params=None, json=None, headers=None,
                   expect=(200, 201, 204)):
        if calls is not None:
            calls.append((method, url, params, json))
        return msg

    async def fetch(url, params=None, headers=None, expect=(200,)):
        if fetched is not None:
            fetched.append(url)
        return json.dumps({"data": base64.urlsafe_b64encode(content)
                           .decode().rstrip("=")}).encode()

    monkeypatch.setattr(gauth, "call", call)
    monkeypatch.setattr(gauth, "fetch_bytes", fetch)


# ---------- what a read tells the model ----------

def test_read_numbers_the_files_so_one_can_be_named(tmp_path, monkeypatch):
    fake_google(monkeypatch,
                message([("a.pdf", "a1", 2048), ("b.png", "a2", 5 * 1024 * 1024)]))
    out = run(gmail.mail_read({"message_id": "m1"}, Ctx(tmp_path)))
    assert "1. a.pdf (2048 bytes)" in out
    assert "2. b.png (5.0 MB)" in out


# ---------- saving one ----------

def test_the_file_is_saved_into_his_downloads_folder(tmp_path, monkeypatch):
    calls, fetched = [], []
    fake_google(monkeypatch, message([("invoice.pdf", "a1", 11)]),
                content=b"%PDF-1.4 hi", calls=calls, fetched=fetched)
    out = run(gmail.mail_attachment({"message_id": "m1", "index": 1},
                                    Ctx(tmp_path)))
    saved = tmp_path / "ws" / "Downloads" / "invoice.pdf"
    assert saved.read_bytes() == b"%PDF-1.4 hi"
    assert str(saved) in out
    assert fetched and fetched[0].endswith("/messages/m1/attachments/a1")


def test_a_senders_filename_cannot_leave_his_folder(tmp_path, monkeypatch):
    fake_google(monkeypatch, message([("../../etc/passwd", "a1", 4)]),
                content=b"root")
    run(gmail.mail_attachment({"message_id": "m1"}, Ctx(tmp_path)))
    assert (tmp_path / "ws" / "Downloads" / "passwd").read_bytes() == b"root"
    assert not (tmp_path / "etc").exists()


def test_two_files_with_the_same_name_do_not_overwrite_each_other(
        tmp_path, monkeypatch):
    fake_google(monkeypatch, message([("a.pdf", "a1", 4)]), content=b"one")
    run(gmail.mail_attachment({"message_id": "m1"}, Ctx(tmp_path)))
    fake_google(monkeypatch, message([("a.pdf", "a1", 4)]), content=b"two")
    out = run(gmail.mail_attachment({"message_id": "m1"}, Ctx(tmp_path)))
    folder = tmp_path / "ws" / "Downloads"
    assert (folder / "a.pdf").read_bytes() == b"one"
    assert (folder / "a (2).pdf").read_bytes() == b"two"
    assert "a (2).pdf" in out


def test_a_file_over_the_cap_is_refused_before_anything_is_fetched(
        tmp_path, monkeypatch):
    fetched = []
    fake_google(monkeypatch,
                message([("huge.zip", "a1", gmail.ATTACH_CAP + 1)]),
                fetched=fetched)
    out = run(gmail.mail_attachment({"message_id": "m1"}, Ctx(tmp_path)))
    assert "over the 20 MB" in out
    assert fetched == []


def test_two_files_need_a_number_and_the_answer_names_them(
        tmp_path, monkeypatch):
    fake_google(monkeypatch,
                message([("a.pdf", "a1", 4), ("b.pdf", "a2", 4)]))
    with pytest.raises(gmail.MailError) as e:
        run(gmail.mail_attachment({"message_id": "m1"}, Ctx(tmp_path)))
    assert "1. a.pdf" in str(e.value) and "2. b.pdf" in str(e.value)


def test_a_file_can_be_named_instead_of_numbered(tmp_path, monkeypatch):
    fake_google(monkeypatch,
                message([("a.pdf", "a1", 4), ("b.pdf", "a2", 4)]),
                content=b"two")
    run(gmail.mail_attachment({"message_id": "m1", "name": "b.pdf"},
                              Ctx(tmp_path)))
    assert (tmp_path / "ws" / "Downloads" / "b.pdf").read_bytes() == b"two"
    assert not (tmp_path / "ws" / "Downloads" / "a.pdf").exists()


# ---------- sending one ----------

def test_the_raw_message_carries_the_file_and_its_name():
    raw = gmail.build_raw(to="ana@example.com", subject="Hi", body="one",
                          attachments=(("report.pdf", "application/pdf",
                                        b"%PDF-x"),))
    msg = message_from_bytes(base64.urlsafe_b64decode(raw),
                             policy=default_policy)
    att = list(msg.iter_attachments())
    assert [a.get_filename() for a in att] == ["report.pdf"]
    assert att[0].get_content() == b"%PDF-x"
    assert att[0].get_content_type() == "application/pdf"
    # the body is still there, as both parts
    types = [p.get_content_type() for p in msg.walk()]
    assert "text/plain" in types and "text/html" in types


def test_a_send_takes_a_file_from_his_folder_and_the_bytes_leave(
        tmp_path, monkeypatch):
    ctx = ToolContext(SimpleNamespace(data_dir=str(tmp_path),
                                      timezone="Asia/Calcutta"),
                      Store(str(tmp_path)))
    (tmp_path / "out").mkdir(exist_ok=True)
    (tmp_path / "out" / "note.txt").write_text("hello file")
    calls = []
    fake_google(monkeypatch, {"id": "s1", "labels": ["SENT"]}, calls=calls)
    out = run(tools.run_tool(
        "mail_send",
        {"to": "ana@example.com", "subject": "x", "body": "y",
         "attach": ["out/note.txt"]}, ctx, origin="internal"))
    assert "sent to ana@example.com" in out
    sent = [c for c in calls if str(c[1]).endswith("/messages/send")]
    msg = message_from_bytes(base64.urlsafe_b64decode(sent[0][3]["raw"]),
                             policy=default_policy)
    att = list(msg.iter_attachments())[0]
    assert att.get_filename() == "note.txt"
    assert att.get_payload(decode=True) == b"hello file"


def test_a_file_outside_his_space_is_refused_and_nothing_is_composed(
        tmp_path, monkeypatch):
    ctx = ToolContext(SimpleNamespace(data_dir=str(tmp_path),
                                      timezone="Asia/Calcutta"),
                      Store(str(tmp_path)))
    calls = []
    fake_google(monkeypatch, {"id": "s1", "labels": ["SENT"]}, calls=calls)
    out = run(tools.run_tool(
        "mail_send",
        {"to": "ana@example.com", "subject": "x", "body": "y",
         "attach": ["/etc/hostname"]}, ctx, origin="internal"))
    assert "outside it" in out
    assert calls == []


def test_a_missing_file_is_named_before_anything_is_sent(tmp_path, monkeypatch):
    ctx = ToolContext(SimpleNamespace(data_dir=str(tmp_path),
                                      timezone="Asia/Calcutta"),
                      Store(str(tmp_path)))
    calls = []
    fake_google(monkeypatch, {"id": "s1", "labels": ["SENT"]}, calls=calls)
    out = run(tools.run_tool(
        "mail_send",
        {"to": "ana@example.com", "subject": "x", "body": "y",
         "attach": ["out/nope.txt"]}, ctx, origin="internal"))
    assert "there is no file at" in out
    assert calls == []


def test_an_empty_file_is_not_attached_silently(tmp_path, monkeypatch):
    ctx = ToolContext(SimpleNamespace(data_dir=str(tmp_path),
                                      timezone="Asia/Calcutta"),
                      Store(str(tmp_path)))
    (tmp_path / "out").mkdir(exist_ok=True)
    (tmp_path / "out" / "empty.txt").write_text("")
    calls = []
    fake_google(monkeypatch, {"id": "s1", "labels": ["SENT"]}, calls=calls)
    out = run(tools.run_tool(
        "mail_send",
        {"to": "ana@example.com", "subject": "x", "body": "y",
         "attach": ["out/empty.txt"]}, ctx, origin="internal"))
    assert "empty" in out
    assert calls == []


def test_a_draft_carries_the_file_without_sending_anything(tmp_path, monkeypatch):
    ctx = ToolContext(SimpleNamespace(data_dir=str(tmp_path),
                                      timezone="Asia/Calcutta"),
                      Store(str(tmp_path)))
    (tmp_path / "out").mkdir(exist_ok=True)
    (tmp_path / "out" / "note.txt").write_text("hello file")
    calls = []
    fake_google(monkeypatch, {"id": "d1"}, calls=calls)
    out = run(tools.run_tool(
        "mail_draft",
        {"to": "ana@example.com", "subject": "x", "body": "y",
         "attach": ["out/note.txt"]}, ctx, origin="internal"))
    assert "Nothing was sent" in out
    posted = [c for c in calls if str(c[1]).endswith("/drafts")]
    msg = message_from_bytes(
        base64.urlsafe_b64decode(posted[0][3]["message"]["raw"]),
        policy=default_policy)
    assert [a.get_filename() for a in msg.iter_attachments()] == ["note.txt"]
