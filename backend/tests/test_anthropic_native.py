"""The native Anthropic path: our turn in their shape, their reply in ours,
and a native failure that lands on the compatible route instead of on him.

Off by default, so nothing changes for a build that does not set it. With it
on, the request goes to <base>/messages with the Messages API's body, and a
reply with a tool_use block comes back in the shape the loop already reads.
"""
import asyncio
import json
import os

from stick.config import Config, Provider
from stick.llm import LLM

SYSTEM = "You are Solus, his agent."
TOOLS = [{"type": "function", "function": {
    "name": "person", "description": "his people",
    "parameters": {"type": "object",
                   "properties": {"name": {"type": "string"}}}}}]


class Resp:
    def __init__(self, status=200, body=None, text=""):
        self.status_code = status
        self._body = body or {}
        self.text = text or json.dumps(self._body)

    def json(self):
        return self._body


NATIVE_OK = Resp(200, {
    "content": [{"type": "text", "text": "Checking."},
                {"type": "tool_use", "id": "toolu_1", "name": "person",
                 "input": {"name": "Suresh"}}],
    "stop_reason": "tool_use",
    "usage": {"input_tokens": 11, "output_tokens": 7}})

COMPAT_OK = Resp(200, {"choices": [{"message": {"content": "compat"},
                                    "finish_reason": "stop"}],
                       "usage": {}})


class Client:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def post(self, url, headers=None, json=None, timeout=None):
        self.calls.append((url, headers or {}, json or {}))
        return self.responses.pop(0) if self.responses else COMPAT_OK


def _llm(tmp_path, native=True, responses=None):
    os.environ["K_ONE"] = "sk-test"
    p = Provider(name="anthropic", base_url="https://api.anthropic.com/v1",
                 api_key_env="K_ONE", model="claude-x")
    cfg = Config(telegram_token_env="T", allowed_users=[1], providers=[p],
                 data_dir=str(tmp_path), anthropic_native=native)
    llm = LLM(cfg)
    llm._client = Client(responses or [NATIVE_OK])
    return llm, p


MESSAGES = [
    {"role": "system", "content": SYSTEM},
    {"role": "user", "content": "who is Suresh"},
    {"role": "assistant", "content": None,
     "tool_calls": [{"id": "call_1", "type": "function",
                     "function": {"name": "person",
                                  "arguments": '{"name": "Suresh"}'}}]},
    {"role": "tool", "tool_call_id": "call_1", "content": "my landlord"},
]


def _call(llm, p, messages=None):
    return asyncio.run(asyncio.wait_for(
        llm._call(p, messages or MESSAGES, TOOLS, 256), 30))


def test_the_turn_goes_to_the_messages_api_in_its_shape(tmp_path):
    llm, p = _llm(tmp_path)
    out = _call(llm, p)
    url, headers, body = llm._client.calls[0]
    assert url == "https://api.anthropic.com/v1/messages"
    assert headers["x-api-key"] == "sk-test"
    assert headers["anthropic-version"] == "2023-06-01"
    assert body["system"] == SYSTEM                  # a field, not a message
    assert [m["role"] for m in body["messages"]] == \
        ["user", "assistant", "user"]
    assert body["messages"][1]["content"][0]["type"] == "tool_use"
    assert body["messages"][1]["content"][0]["input"] == {"name": "Suresh"}
    assert body["messages"][2]["content"][0]["type"] == "tool_result"
    assert body["messages"][2]["content"][0]["tool_use_id"] == "call_1"
    assert body["tools"][0]["name"] == "person"      # input_schema, not params
    assert "input_schema" in body["tools"][0]
    assert body["tool_choice"] == {"type": "auto"}
    # their reply, in the shape the loop reads
    assert out["content"] == "Checking."
    assert out["tool_calls"][0]["function"]["name"] == "person"
    assert json.loads(out["tool_calls"][0]["function"]["arguments"]) == \
        {"name": "Suresh"}
    assert out["usage"]["prompt_tokens"] == 11
    assert out["truncated"] is False


def test_off_by_default_so_the_compatible_route_is_untouched(tmp_path):
    llm, p = _llm(tmp_path, native=False, responses=[COMPAT_OK])
    out = _call(llm, p)
    url = llm._client.calls[0][0]
    assert url.endswith("/chat/completions")
    assert out["content"] == "compat"


def test_a_native_failure_lands_on_the_compatible_route_once(tmp_path):
    llm, p = _llm(tmp_path, responses=[
        Resp(500, {}, "boom"), COMPAT_OK, COMPAT_OK])
    out = _call(llm, p)
    assert out["content"] == "compat"                # his turn still happened
    assert llm._client.calls[0][0].endswith("/messages")
    assert llm._client.calls[1][0].endswith("/chat/completions")
    assert p.name in llm._no_native
    _call(llm, p)                                    # never native again
    assert llm._client.calls[2][0].endswith("/chat/completions")


def test_an_empty_native_reply_is_a_failure_not_an_answer(tmp_path):
    llm, p = _llm(tmp_path, responses=[
        Resp(200, {"content": [], "stop_reason": "end_turn"}), COMPAT_OK])
    out = _call(llm, p)
    assert out["content"] == "compat"
    assert p.name in llm._no_native
