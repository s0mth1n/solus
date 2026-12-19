"""The behavioural sentences in docs/APP_INTERFACE.md, executed.

Each test names the sentence it holds. A sentence in that file without a test
here (or a test elsewhere it points at) is not a promise; the file says so at
the top. These are the six sentences that read as specification:

  1. a server file is not trusted on its own: until the owner approves it,
     GET /v1/mcp shows locked with the pending servers, and nothing starts.
  2. no "Always" for MCP; only `safe_tools` skip the prompt.
  3. loopback and private addresses need `allow_local`; link-local, multicast
     and reserved never pass.
  4. /v1/usage also returns `unpriced_calls`, `estimated_calls` and `warnings`.
  5. `python3 -m evals` runs end-to-end scenarios against a scripted model.
  6. GET /v1/device returns `all_files_access`, absent until it is reported.
  7. a card closes with an "approval_resolved" event carrying its id and
     status, and the file above names that event, so a client can fold it.
"""
import json
import os
import re
import pathlib
import subprocess
import sys

import pytest

from solus import mcp
from solus.store import Store
from test_appapi import make, req
from test_core import make_app, run

ROOT = pathlib.Path(__file__).resolve().parents[2]


def _mcp_file(tmp_path, **server):
    cfg = {"servers": {"fake": dict(
        {"transport": "stdio", "command": sys.executable,
         "args": ["-c", "import sys; sys.stdin.read()"]}, **server)}}
    p = tmp_path / "mcp.json"
    p.write_text(json.dumps(cfg))
    return str(p)


def test_a_server_file_is_locked_until_the_owner_approves_it(tmp_path):
    """Sentence 1: never approved means locked, the servers are listed as
    pending, and nothing has started."""
    path = _mcp_file(tmp_path)
    m = mcp.McpManager(path, pin="")        # never approved
    st = m.status()
    assert st["locked"] is True, st
    assert [p["name"] for p in st["pending"]] == ["fake"], st
    assert m.map == {}, "a tool was discovered from an unapproved file"
    # the hash the owner looked at is what unlocks it
    m2 = mcp.McpManager(path, pin=mcp.McpManager.file_hash(path))
    assert m2.status()["locked"] is False


def test_only_safe_tools_skip_the_mcp_prompt(tmp_path):
    """Sentence 2: `safe_tools` skip the prompt, every other tool asks.

    risky() is the gate the call path reads (agent.py: mcp.risky(name) decides
    whether the card goes out), so it is driven here with a real manager whose
    map says which server a tool came from.
    """
    path = _mcp_file(tmp_path, safe_tools=["read"])
    m = mcp.McpManager(path, pin=mcp.McpManager.file_hash(path))
    m.map = {"mcp__fake__read": ("fake", "read"),
             "mcp__fake__write": ("fake", "write")}
    assert m.risky("mcp__fake__write") is True, "a non-safe tool skipped the ask"
    assert m.risky("mcp__fake__read") is False, "a safe_tools entry still asked"


def test_loopback_and_private_addresses_need_allow_local():
    """Sentence 3: private needs allow_local; link-local, multicast and
    reserved never pass, allow_local or not."""
    closed = mcp.HttpClient(mcp.ServerCfg(name="s", transport="http",
                                          url="http://127.0.0.1:9/mcp"))
    with pytest.raises(mcp.McpError):
        closed._ip_check("127.0.0.1")
    open_ = mcp.HttpClient(mcp.ServerCfg(name="s", transport="http",
                                         url="http://127.0.0.1:9/mcp",
                                         allow_local=True))
    open_._ip_check("127.0.0.1")            # private, allowed
    for never in ("169.254.169.254", "224.0.0.1", "0.0.0.0"):
        with pytest.raises(mcp.McpError):
            open_._ip_check(never)


def test_usage_payload_carries_unpriced_estimated_and_warnings(tmp_path):
    """Sentence 4: /v1/usage also returns the three fields."""
    api, _got = make(tmp_path)

    async def go():
        await api.start()
        try:
            status, payload = await req(api, "GET", "/v1/usage")
        finally:
            await api.stop()
        return status, json.loads(payload)
    status, body = run(go())
    assert status == 200, body
    for key in ("unpriced_calls", "estimated_calls", "warnings"):
        assert key in body, (key, sorted(body))


def test_the_evals_entry_point_runs():
    """Sentence 5: `python3 -m evals` is a real entry point."""
    # `python3 -m evals` is run from backend/, where the package lives
    out = subprocess.run([sys.executable, "-m", "evals", "--help"],
                         capture_output=True, text=True,
                         cwd=str(ROOT / "backend"))
    assert out.returncode == 0, (out.stdout[-400:], out.stderr[-400:])
    assert "evals" in (out.stdout + out.stderr).lower()


def test_device_payload_carries_all_files_access_only_after_it_is_reported(tmp_path):
    """Sentence 6: absent until reported, then present."""
    api, _got = make(tmp_path)

    async def go():
        await api.start()
        try:
            s1, p1 = await req(api, "GET", "/v1/device")
            s2, p2 = await req(api, "POST", "/v1/device",
                               {"all_files_access": True})
            s3, p3 = await req(api, "GET", "/v1/device")
        finally:
            await api.stop()
        return (s1, json.loads(p1)), (s2, json.loads(p2)), (s3, json.loads(p3))
    (s1, before), (s2, _mid), (s3, after) = run(go())
    assert s1 == 200 and s3 == 200, (before, after)
    assert "all_files_access" not in before, before
    assert after.get("all_files_access") is True, after


def test_a_card_closes_with_an_approval_resolved_event_the_doc_names(tmp_path):
    """The sentence the app's own fix depends on: a resolved card is closed by
    an event, and the interface file says so.

    Why this is here and not in Kotlin: the app half of this contract cannot be
    run where the Python suite runs (no Gradle, no network for the Android
    dependencies), so the half that CAN be pinned is pinned - what the server
    emits when a card is answered elsewhere, and whether the file the app is
    written against names that event at all. It did not: the event list stopped
    at "approval", with no status field and no closing event, which is exactly
    why an app could hold a card that had already been answered.
    """
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    seen = []

    class Recorder:
        def emit(self, type_, **kw):
            seen.append((type_, kw))

    app.appapi = Recorder()
    try:
        for status in ("approved", "denied", "timeout", "cancelled"):
            app._resolved("ap-7", status, {"choice": "once"} if status ==
                          "approved" else None)
    finally:
        srv.stop()
    assert [t for t, _ in seen] == ["approval_resolved"] * 4, seen
    for (_, kw), status in zip(seen, ("approved", "denied", "timeout",
                                      "cancelled")):
        body = kw.get("approval") or {}
        assert body.get("id") == "ap-7", body
        assert body.get("status") == status, body
    assert seen[0][1]["approval"].get("choice") == "once", seen[0]

    text = (ROOT / "docs" / "APP_INTERFACE.md").read_text(encoding="utf-8")
    # IN THE EVENT LIST, NOT JUST SOMEWHERE IN THE FILE (12-19): a sentence
    # that mentions the name is not the contract a client codes against. The
    # type enumeration is where an app reads which events it must handle, so
    # that is what has to name it.
    m = re.search(r'"type":(.*?)\}', text, re.S)
    assert m, "the interface file has no event type list"
    assert "approval_resolved" in m.group(1), \
        "the event list does not name the event that closes a card"
    for status in ("approved", "denied", "timeout", "cancelled"):
        assert status in text, status
