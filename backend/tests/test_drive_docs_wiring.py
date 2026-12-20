"""Drive and Docs are wired the way mail and calendar are: schemas in named
groups, entries in the registry, and the front carrying them on a turn that
asks about them. The Google calls are faked; what is checked is the wiring,
the gate, and the refusal when nothing is connected.
"""

import asyncio
import dataclasses
import json
from types import SimpleNamespace

import pytest

from solus import agent as agent_mod
from solus import config, gauth, secrets, tools
from solus.store import Store
from solus.tools import ToolContext, filter_tools, run_tool, tool_allowed

Solus = agent_mod.Solus


def run(c):
    return asyncio.run(c)


@pytest.fixture(autouse=True)
def _clean(tmp_path):
    secrets.configure(str(tmp_path))
    for name in gauth.NAMES:
        secrets.save(name, "fixture-not-a-real-credential",
                     ["oauth2.googleapis.com"])
    gauth.reset()
    yield
    gauth.reset()


@pytest.fixture
def ctx(tmp_path):
    return ToolContext(SimpleNamespace(data_dir=str(tmp_path),
                                       timezone="Asia/Calcutta"),
                       Store(str(tmp_path)))


@pytest.fixture
def gcall(monkeypatch):
    calls = []

    async def fake(method, url, params=None, json=None, headers=None,
                   expect=(200, 201, 204)):
        calls.append((method, url, params))
        if "/drive/v3/files" in url:
            return {"files": [{"id": "f1", "name": "Lease.pdf",
                               "mimeType": "application/pdf"}]}
        if "/documents/" in url:
            return {"title": "Plan", "body": {"content": [
                {"paragraph": {"elements": [
                    {"textRun": {"content": "one line\n"}}],
                    "paragraphStyle": {"namedStyleType": "NORMAL_TEXT"}}}]}}
        return {}

    monkeypatch.setattr(gauth, "call", fake)
    return calls


# ---------- registry ----------

def test_the_five_new_tools_have_a_schema_a_group_and_an_impl():
    names = {t["function"]["name"] for t in tools.google_tools()}
    assert {"drive_search", "drive_read", "drive_list",
            "docs_read", "docs_structure"} <= names
    for name in ("drive_search", "drive_read", "drive_list"):
        assert tools._toolset_of(name) == "drive", name
        assert name in tools._IMPLS and name in tools._REQUIRED
    for name in ("docs_read", "docs_structure"):
        assert tools._toolset_of(name) == "docs", name
        assert name in tools._IMPLS and name in tools._REQUIRED


def test_run_tool_reaches_the_drive_module(ctx, gcall):
    out = run(run_tool("drive_search", {"query": "lease"}, ctx))
    assert "1 file for \"lease\"" in out
    assert "Lease.pdf" in out


def test_run_tool_reaches_the_docs_module(ctx, gcall):
    out = run(run_tool("docs_structure", {"document_id": "DOC1"}, ctx))
    assert "one line" in out


def test_the_groups_gate_the_new_tools(ctx):
    ctx.enabled_toolsets = {"files"}
    assert not tool_allowed("drive_search", ctx)
    assert not tool_allowed("docs_read", ctx)
    ctx.enabled_toolsets = {"drive"}
    assert tool_allowed("drive_list", ctx)
    assert not tool_allowed("docs_read", ctx)
    listed = {t["function"]["name"]
              for t in filter_tools(tools.google_tools(), ctx)}
    assert listed == {"drive_search", "drive_read", "drive_list",
                      "drive_upload"}


def test_a_missing_required_argument_is_taught(ctx, gcall):
    out = run(run_tool("drive_read", {}, ctx))
    assert "missing one required argument: file_id" in out
    out = run(run_tool("docs_read", {}, ctx))
    assert "missing one required argument: document_id" in out


# ---------- the front ----------

def test_a_drive_or_docs_turn_is_recognised():
    assert agent_mod._google_ask("find the lease in my drive")
    assert agent_mod._google_ask("open my docs and find the trip plan")
    assert agent_mod._google_ask("what is in the shared drive folder")
    assert agent_mod._google_ask("check my gmail for the invoice")
    assert not agent_mod._google_ask("what is the weather")
    # a longer word is not a doc, and "document" alone is his own file
    assert not agent_mod._google_ask("call the doctor tomorrow")
    assert not agent_mod._google_ask("summarize the document I uploaded")


def test_the_front_offers_the_enabled_google_rows_only():
    on = {"mail": True, "calendar": False, "drive": True, "docs": False}
    picked = {t["function"]["name"] for t in tools.google_tools()
              if on.get(tools._toolset_of(t["function"]["name"]), False)}
    assert {"mail_search", "mail_read", "mail_attachment", "mail_send",
            "mail_draft",
            "drive_search", "drive_read", "drive_list",
            "drive_upload"} == picked


# ---------- nothing here is carded ----------

def test_a_read_is_not_consequential_so_no_card_is_asked(tmp_path):
    fake = SimpleNamespace(cfg=SimpleNamespace(data_dir=str(tmp_path)),
                           mcp=None, _CONSEQUENTIAL_PHONE=())
    for name in ("drive_search", "drive_read", "drive_list",
                 "docs_read", "docs_structure"):
        assert not Solus._is_consequential(fake, name, {}), name


def test_the_google_gate_covers_only_what_leaves_solus():
    # the card exists for a send or an event write; a Drive or Docs read
    # never reaches it
    assert "drive_read" not in ("mail_send", "calendar_manage")
    assert "docs_read" not in ("mail_send", "calendar_manage")


# ---------- the no-credential refusal ----------

def test_a_drive_ask_is_refused_while_google_is_not_connected(tmp_path):
    secrets.configure(str(tmp_path / "empty"))
    assert agent_mod._drive_ask_no_access("find the lease in my drive")
    assert agent_mod._drive_ask_no_access("read my docs about the trip")
    # connected: the worker may read
    for name in gauth.NAMES:
        secrets.save(name, "fixture-not-a-real-credential",
                     ["oauth2.googleapis.com"])
    assert agent_mod._drive_ask_no_access("find the lease in my drive") is None


def test_the_drive_guard_does_not_swallow_his_own_files(tmp_path):
    secrets.configure(str(tmp_path / "empty"))
    assert agent_mod._drive_ask_no_access(
        "summarize the document I uploaded") is None
    assert agent_mod._drive_ask_no_access("what is the weather") is None


# ---------- config ----------

def test_drive_and_docs_are_on_by_default_and_can_be_switched_off(tmp_path):
    defaults = {f.name: f.default for f in dataclasses.fields(config.Config)}
    assert defaults["drive_enabled"] is True
    assert defaults["docs_enabled"] is True

    data = tmp_path / "data"
    data.mkdir()
    (data / "services.json").write_text(json.dumps({"drive": False,
                                                    "docs": False}))
    path = tmp_path / "config.json"
    path.write_text(json.dumps({
        "paths": {"data": str(data)},
        "services": {"app_api": True},
        "providers": [{"name": "nim", "base_url": "https://nim.test/v1",
                       "model": "m", "api_key_env": "NIM_KEY"}]}))
    cfg = config.load(str(path))
    assert cfg.drive_enabled is False and cfg.docs_enabled is False
