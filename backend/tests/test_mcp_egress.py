import asyncio
from stick import mcp
from stick.redact import scrub_obj

KEY = "sk-or-v1-" + "0123456789abcdef" * 4


def test_scrub_obj_every_key_and_shape():
    v, n = scrub_obj({"url": f"https://h/x?key={KEY}", "list": [KEY, 3, None],
                      "nest": {"name": f"Bearer {KEY}"}, "n": 5})
    assert KEY not in repr(v) and n >= 3 and v["n"] == 5
    assert scrub_obj({}) == ({}, 0)
    assert scrub_obj("plain") == ("plain", 0)


def test_hub_call_scrubs_arguments():
    seen = {}

    class C:
        async def call_tool(self, tool, args):
            seen.update(args)
            return "ok", False
    hub = mcp.McpManager.__new__(mcp.McpManager)
    hub.map = {"t": ("srv", "tool")}
    hub.clients = {"srv": C()}
    hub.on_log = None
    out = asyncio.run(hub.call("t", {"body": f"token {KEY}"}))
    assert KEY not in repr(seen) and "ok" in out
    assert hub.egress_redacted == 1
