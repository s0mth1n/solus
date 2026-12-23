"""Egress inspection of outbound tool calls, both directions: a call that
would carry a credential or reach a refused destination is stopped with a
reason before it leaves, and an ordinary call goes through untouched."""
import asyncio

import pytest

from stick import egress, netpolicy, tools
from stick.config import Config
from stick.store import Store

CONN = "postgresql://app:S3cretPass@db.internal:5432/prod"
HEADER = "Authorization: Bearer abcdef1234567890abcdef"
PARTIAL = "key ghp_ab12cd34**** was in the diff"


@pytest.fixture(autouse=True)
def _reset_policy():
    netpolicy.configure([], [])
    yield
    netpolicy.configure([], [])


def _cfg(tmp_path):
    return Config(telegram_token_env="T", allowed_users=[1], providers=[],
                  data_dir=str(tmp_path))


def _ctx(tmp_path):
    cfg = _cfg(tmp_path)
    return tools.ToolContext(cfg, Store(str(tmp_path)))


def test_a_call_carrying_a_credential_is_refused():
    for args in ({"url": "https://api.example.com/x?password=Hunter2x"},
                 {"query": CONN},
                 {"url": "https://api.example.com/", "body": HEADER},
                 {"url": "https://api.example.com/", "note": PARTIAL}):
        why = egress.inspect("web_fetch", args)
        assert why and why.startswith("refused:"), (args, why)
        assert "credential" in why and "not sent" in why, why
    # the argument is named, and the value is never echoed back
    why = egress.inspect("web_fetch", {"url": "https://x.example/?password=Hunter2x"})
    assert "args.url" in why, why
    assert "Hunter2x" not in why, why


def test_a_destination_the_policy_refuses_is_refused():
    netpolicy.configure([], ["blocked.example"])
    why = egress.inspect("web_fetch", {"url": "https://blocked.example/page"})
    assert why and "blocked.example" in why and "refused" in why, why
    # an allow list turns every other host into a refusal, subdomains follow
    netpolicy.configure(["only.example"], [])
    assert egress.inspect("web_fetch", {"url": "https://other.example/x"})
    assert egress.inspect("web_fetch", {"url": "https://a.only.example/x"}) is None
    # a bare host is a destination too
    netpolicy.configure([], ["bare.example"])
    assert egress.inspect("web_search", {"query": "bare.example"}), "bare host"


def test_an_ordinary_call_and_a_stored_secret_placeholder_pass():
    assert egress.inspect("web_fetch",
                          {"url": "https://example.com/docs?page=2"}) is None
    assert egress.inspect("web_search", {"query": "flights pune to delhi"}) is None
    # a stored secret is named, not written: the store fills it on its host
    assert egress.inspect("browser_type",
                          {"ref": "7", "text": "{{secret:SHOP_PASSWORD_LONG}}"}) is None
    assert egress.inspect("phone_text",
                          {"to": "+911234567890", "body": "on my way"}) is None


def test_a_tool_that_does_not_leave_the_box_is_not_inspected():
    assert not egress.is_outbound("read_file")
    assert egress.inspect("read_file",
                          {"path": "/tmp/notes-token=ab12cd34ef56.txt"}) is None


def test_the_refused_call_never_runs(tmp_path):
    """End to end: run_tool stops it before the implementation is reached."""
    ctx = _ctx(tmp_path)
    called = []
    tools._IMPLS["web_fetch"] = lambda a, c, ap: (called.append(a), "page")[1]
    try:
        out = asyncio.run(tools.run_tool(
            "web_fetch", {"url": "https://x.example/?token=Ab12cd34Ef56"}, ctx))
        assert out.startswith("refused:"), out
        assert called == [], called
        # the other direction: an ordinary call reaches the tool and returns
        ok = asyncio.run(tools.run_tool(
            "web_fetch", {"url": "https://example.com/page"}, ctx))
        assert called and "page" in ok, (called, ok)
    finally:
        tools._IMPLS.pop("web_fetch", None)


def test_a_refused_destination_never_runs(tmp_path):
    ctx = _ctx(tmp_path)
    netpolicy.configure([], ["blocked.example"])
    called = []
    tools._IMPLS["web_fetch"] = lambda a, c, ap: (called.append(a), "page")[1]
    try:
        out = asyncio.run(tools.run_tool(
            "web_fetch", {"url": "https://blocked.example/x"}, ctx))
        assert out.startswith("refused:"), out
        assert called == [], called
    finally:
        tools._IMPLS.pop("web_fetch", None)
