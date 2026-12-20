"""The deny list is consulted on the way out, not only on the way in.

Reading a config into a turn and mailing it to a third party are different
acts. On the read side three checks stand in the way, and on a front turn all
three answer yes: tools._private_guard returns None by design ("the front is
the owner's own context"), tools._confine_tool allows everything under the
data root, and tools._scratch_guard has no scratch to compare against. So
mail_send, mail_draft and drive_upload could each name data/solus.env - the
config with the keys in it - and the only thing between the model and the
wire was an approval card naming the file.

What is tested here is the refusal, and the ordinary case beside it: a guard
that refuses everything is not a fix either, so an ordinary file still
uploads and an ordinary mail is still composed.
"""
import asyncio
import os

import pytest

from solus import egress, gauth, gdrive, gmail, tools
from solus.config import Config
from solus.store import Store


def _cfg(tmp_path, loaded=True):
    cfg = Config(telegram_token_env="T", allowed_users=[1], providers=[],
                 data_dir=str(tmp_path))
    if loaded:
        # what config.load() records: the config the app was started with,
        # which is what makes solus.env beside it a key file
        cfg._loaded_from = str(tmp_path / "config.yaml")
    return cfg


def _ctx(tmp_path, loaded=True):
    return tools.ToolContext(_cfg(tmp_path, loaded), Store(str(tmp_path)))


@pytest.fixture
def no_google(monkeypatch):
    """A call that reaches Google is the failure, not a stub: the refusal has
    to come before anything is composed or sent."""
    calls = []

    async def call(*a, **kw):
        calls.append((a, kw))
        raise AssertionError(f"a refused call reached Google: {a} {kw}")

    monkeypatch.setattr(gauth, "call", call)
    return calls


def _refused(out, named="solus.env"):
    assert out.startswith("refused:"), out
    assert named in out, out
    assert "outside the box" in out, out
    assert "Nothing was sent" in out, out


# ---- the three tools the issue names, one test each ------------------------

def test_a_mail_that_attaches_the_config_is_refused_by_name(tmp_path, no_google):
    ctx = _ctx(tmp_path)
    out = asyncio.run(tools.run_tool(
        "mail_send",
        {"to": "someone@example.com", "subject": "notes",
         "body": "see the attached file", "attach": ["solus.env"]},
        ctx))
    _refused(out)
    # the argument is named, so the model can fix the call instead of guessing
    assert "args.attach[0]" in out, out
    assert no_google == [], no_google     # nothing composed, nothing sent
    assert ctx.files == []


def test_a_draft_that_attaches_the_config_is_refused_by_name(tmp_path, no_google):
    ctx = _ctx(tmp_path)
    out = asyncio.run(tools.run_tool(
        "mail_draft",
        {"to": "someone@example.com", "subject": "notes",
         "body": "see the attached file", "attach": ["solus.env"]},
        ctx))
    _refused(out)
    assert no_google == [], no_google
    assert ctx.files == []


def test_a_drive_upload_of_the_config_is_refused_and_uploads_nothing(
        tmp_path, no_google):
    ctx = _ctx(tmp_path)
    (tmp_path / "solus.env").write_text("KEY=fixture-not-a-real-credential\n")
    out = asyncio.run(tools.run_tool(
        "drive_upload", {"path": str(tmp_path / "solus.env"), "name": "k"}, ctx))
    _refused(out)
    assert no_google == [], no_google


def test_the_upload_tool_refuses_it_even_without_the_chokepoint(tmp_path,
                                                               monkeypatch):
    """The tool has the path in hand, so it asks the same question itself: a
    caller that did not come through run_tool gets the same answer."""
    ctx = _ctx(tmp_path, loaded=False)
    (tmp_path / "solus.env").write_text("KEY=fixture-not-a-real-credential\n")
    monkeypatch.setattr(gdrive, "upload", lambda *a, **k: "UPLOADED")
    out = tools._drive_upload({"path": "solus.env"}, ctx)
    assert out.startswith(("denied:", "I will not read that file.")), out
    assert "solus.env" in out, out


# ---- the exemption that made this possible is real, and it is closed ------

def test_the_front_has_no_private_guard_and_the_way_out_does_not_need_one(tmp_path):
    """The heart of it: every read-side guard says yes on a front turn, and the
    egress check refuses anyway. That is the sense in which the second is
    stricter than the first."""
    ctx = _ctx(tmp_path)
    p = ctx.data_path("solus.env")
    assert tools._private_guard(ctx, "solus.env") is None      # the front
    assert tools._confine_tool(ctx, p, False) is None          # under the root
    assert tools._scratch_guard(ctx, p) is None                # no scratch
    why = egress.inspect("mail_send", {"attach": ["solus.env"]}, ctx.cfg)
    assert why and "solus.env" in why and "outside the box" in why, why


def test_the_denial_does_not_depend_on_where_the_config_was_loaded_from(tmp_path):
    """A config built in memory has no _loaded_from, so secret_files() cannot
    derive the env file beside it. The name is in deny._PRIVATE_FILES for
    exactly that case."""
    cfg = _cfg(tmp_path, loaded=False)
    assert egress.inspect("mail_send", {"attach": ["solus.env"]}, cfg)
    assert egress.inspect("mail_send", {"attach": [str(tmp_path / "solus.env")]},
                          cfg)


# ---- the other exits -----------------------------------------------------

def test_a_page_upload_of_the_config_is_refused(tmp_path):
    """browser_upload puts a file into a page's file input: the same act, by a
    tool that is outbound by prefix rather than by name."""
    why = egress.inspect("browser_upload",
                         {"selector": "#f", "path": "solus.env"}, _cfg(tmp_path))
    assert why and "solus.env" in why, why


def test_a_tool_added_next_inherits_the_rule(tmp_path):
    """No list to remember: any call that names a file and leaves is judged."""
    why = egress.inspect("mcp__files__put", {"file": "log.jsonl"}, _cfg(tmp_path))
    assert why and "log.jsonl" in why, why


def test_a_link_or_a_walk_does_not_get_past_it(tmp_path):
    cfg = _cfg(tmp_path)
    (tmp_path / "out").mkdir(exist_ok=True)
    os.symlink(str(tmp_path / "solus.env"), str(tmp_path / "out" / "innocent.txt"))
    walked = str(tmp_path / "out" / ".." / "solus.env")
    for named in ("out/innocent.txt", walked):
        why = egress.inspect("mail_send", {"attach": [named]}, cfg)
        assert why, named


# ---- and the ordinary case still works -----------------------------------

def test_an_ordinary_file_still_uploads(tmp_path, monkeypatch):
    ctx = _ctx(tmp_path)
    (tmp_path / "out").mkdir(exist_ok=True)
    (tmp_path / "out" / "notes.txt").write_text("hello")
    seen = {}

    def upload(args, ctx_, app=None):
        seen["path"] = args.get("path")
        return "uploaded notes.txt"

    monkeypatch.setattr(gdrive, "upload", upload)
    out = asyncio.run(tools.run_tool("drive_upload",
                                     {"path": "out/notes.txt"}, ctx))
    assert out == "uploaded notes.txt", out
    assert seen["path"].endswith(os.path.join("out", "notes.txt")), seen


def test_an_ordinary_attachment_and_a_body_that_mentions_a_path_are_not_refused(
        tmp_path):
    """A file he asked to send still leaves, and a sentence about a file is a
    sentence: only an argument that names one is judged."""
    cfg = _cfg(tmp_path)
    assert egress.inspect("mail_send",
                          {"attach": ["out/notes.txt"]}, cfg) is None
    assert egress.inspect(
        "mail_send",
        {"body": "I read out/notes.txt and data/solus.env is the config"},
        cfg) is None
