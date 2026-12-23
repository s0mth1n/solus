"""Nothing secret leaves for a model provider, whatever the path."""
import json

import httpx

from stick.redact import scrub_messages
from test_failure_paths import make, ok, sse_ok, run

GROQ = "gsk_" + "A1b2C3d4E5" * 3
AWS = "AKIA" + "ABCDEFGHIJKLMNOP"
JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijk123"


def capture(store, text_fn=ok):
    def h(req):
        store.append(req.content.decode())
        return text_fn()(req)
    return h


def test_secrets_never_reach_the_wire_plain_and_stream(tmp_path):
    for fn, stream in ((ok, False), (sse_ok, True)):
        seen = []
        llm = make(tmp_path, [capture(seen, fn)])
        msgs = [{"role": "system", "content": "be nice"},
                {"role": "user", "content": f"my key {GROQ} and {AWS}"},
                {"role": "assistant", "content": None, "tool_calls": [
                    {"id": "c1", "type": "function", "function": {
                        "name": "shell", "arguments":
                        json.dumps({"command": f"curl -H 'x: {JWT}' h"})}}]},
                {"role": "tool", "tool_call_id": "c1",
                 "content": f"token={GROQ}"},
                {"role": "user", "content": [{"type": "text", "text": AWS}]}]
        if stream:
            run(llm.chat_stream(msgs, on_delta=lambda d: None))
        else:
            run(llm.chat(msgs))
        wire = seen[0]
        for s in (GROQ, AWS, JWT):
            assert s not in wire
        assert "be nice" in wire and "c1" in wire and "shell" in wire
        assert llm.egress_redacted >= 4
        assert msgs[1]["content"].count(GROQ) == 1     # caller's list untouched


def test_scrub_edge_cases():
    assert scrub_messages([]) == ([], 0)
    out, n = scrub_messages([{"role": "user", "content": ""},
                             {"role": "user", "content": None},
                             {"role": "user", "content": "é" * 200000}])
    assert n == 0 and len(out[2]["content"]) == 200000
    img = {"type": "image_url", "image_url": {"url": "data:image/png;base64," + "A" * 5000}}
    out, n = scrub_messages([{"role": "user", "content": [img]}])
    assert out[0]["content"][0] == img and n == 0
    out, n = scrub_messages("not a list")          # surprise input: unchanged
    assert out == "not a list"
    out, n = scrub_messages([{"role": "user", "content": GROQ}])
    assert GROQ not in out[0]["content"] and n == 1
    # ids and roles are never rewritten
    out, _ = scrub_messages([{"role": "tool", "tool_call_id": GROQ, "content": "x" * 10}])
    assert out[0]["tool_call_id"] == GROQ


def test_failover_second_provider_is_scrubbed_too(tmp_path):
    seen = []
    llm = make(tmp_path, [lambda r: httpx.Response(503), capture(seen)])
    run(llm.chat([{"role": "user", "content": f"k {GROQ}"}]))
    assert seen and GROQ not in seen[0]
