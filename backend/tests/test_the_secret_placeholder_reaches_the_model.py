"""The model is told to write {{secret:NAME}}, so that exact string has to
reach it (issue 37).

Measured on a live turn: the tool result said `write {{secret:hdfc_netbanking}}
where the value belongs` and the request body the provider received said
`write {{secret:[redacted] where the value belongs`. The labelled-secret
pattern inside the credential-class pass keeps its label, so the name and the
closing braces went with the value.

Two tests on purpose. The first calls redact_egress directly; the second
drives the real request_secret tool result through the real model call and
reads the body the provider was sent, so a fix that only moved the unit test
green would still fail here.
"""
import asyncio
import json
import os

import httpx

from stick import tools
from stick.config import Config, Provider
from stick.llm import LLM
from stick.redact import redact_egress


def test_redact_egress_leaves_the_secret_placeholder_whole():
    line = ("When he saves it, write {{secret:hdfc_netbanking}} where the "
            "value belongs; it is filled in only on the hosts he approved.")
    assert redact_egress(line) == line
    assert "{{secret:[redacted]" not in redact_egress(line)


def test_a_registered_value_beside_the_placeholder_is_still_scrubbed(monkeypatch):
    from stick import redact as R
    monkeypatch.setattr(R, "_LITERALS",
                        set(R._LITERALS) | {"s3cret-value-9f2a"})
    out = redact_egress(
        "key s3cret-value-9f2a, and write {{secret:shop_pw}} where it goes")
    assert "s3cret-value-9f2a" not in out
    assert "{{secret:shop_pw}}" in out


class _App:
    """The one thing request_secret asks of the app: open the link."""

    async def request_secret_link(self, name, hosts, why=""):
        return "http://box.test/s/tok"


def _llm(tmp_path, seen):
    os.environ["K_SP37"] = "k"
    cfg = Config(telegram_token_env="T", allowed_users=[1],
                 providers=[Provider(name="p0", base_url="http://p0.test/v1",
                                     api_key_env="K_SP37", model="m0")],
                 data_dir=str(tmp_path))
    llm = LLM(cfg)

    def route(req):
        seen.append(json.loads(req.content))
        return httpx.Response(200, json={
            "choices": [{"message": {"content": "ok"},
                         "finish_reason": "stop"}],
            "usage": {"total_tokens": 3}})

    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(route))
    return llm


def test_the_request_secret_result_reaches_the_model_whole(tmp_path):
    seen = []
    llm = _llm(tmp_path, seen)
    result = asyncio.run(tools._request_secret(
        {"name": "hdfc_netbanking", "hosts": ["hdfcbank.com"]}, None, _App()))
    assert "{{secret:hdfc_netbanking}}" in result

    messages = [
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "call_1", "type": "function",
             "function": {"name": "request_secret",
                          "arguments": '{"name": "hdfc_netbanking", '
                                       '"hosts": ["hdfcbank.com"]}'}}]},
        {"role": "tool", "tool_call_id": "call_1", "content": result},
    ]
    asyncio.run(llm.chat(messages))
    assert seen, "no request reached the provider"
    body = json.dumps(seen[0])
    assert "{{secret:hdfc_netbanking}}" in body
    assert "{{secret:[redacted]" not in body
