"""Gemini's own generateContent path (row 87), in their shape and back.

Ported from zeroclaw, read 12-17 at 6b22800,
crates/zeroclaw-providers/src/gemini.rs: the request envelope (contents /
systemInstruction / generationConfig with camelCase names), assistant turns
as role "model", the rule that a request may not end on a model turn so a
continuation turn is appended, and the text extraction that skips parts
marked `thought`. Their provider sends NO function declarations, so the tool
shape asserted here is the documented generateContent contract
(tools[].functionDeclarations, toolConfig) and not a port - the commit says
the same thing.

Off by default, like the Anthropic path: the OpenAI-compatible endpoint keeps
working for a build that does not set it, and a native shape the endpoint
rejects costs one fallback call rather than the turn.
"""
import asyncio
import json
import os

from stick.config import Config, Provider
from stick.llm import LLM

SYSTEM = "You are Stick, his agent."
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
    "candidates": [{"content": {"parts": [
        {"text": "Checking."},
        {"functionCall": {"name": "person", "args": {"name": "Suresh"}}}],
        "role": "model"}, "finishReason": "STOP"}],
    "usageMetadata": {"promptTokenCount": 12, "candidatesTokenCount": 5}})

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
    p = Provider(name="gemini",
                 base_url="https://generativelanguage.googleapis.com/v1beta",
                 api_key_env="K_ONE", model="gemini-2.5-flash")
    cfg = Config(telegram_token_env="T", allowed_users=[1], providers=[p],
                 data_dir=str(tmp_path), gemini_native=native)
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


def test_the_turn_goes_to_generate_content_in_its_shape(tmp_path):
    llm, p = _llm(tmp_path)
    out = _call(llm, p)
    url, headers, body = llm._client.calls[0]
    assert url == ("https://generativelanguage.googleapis.com/v1beta"
                   "/models/gemini-2.5-flash:generateContent")
    assert headers["x-goog-api-key"] == "sk-test"
    # the system prompt is a field of its own, not a turn
    assert body["systemInstruction"]["parts"][0]["text"] == SYSTEM
    assert [c["role"] for c in body["contents"]] == ["user", "model", "user"]
    assert body["contents"][1]["parts"][0]["functionCall"] == {
        "name": "person", "args": {"name": "Suresh"}}
    # a functionResponse is keyed by the function's NAME, read off the call
    assert body["contents"][2]["parts"][0]["functionResponse"]["name"] == \
        "person"
    assert body["generationConfig"]["maxOutputTokens"] == 256
    assert body["tools"][0]["functionDeclarations"][0]["name"] == "person"
    assert body["toolConfig"]["functionCallingConfig"]["mode"] == "AUTO"
    # their reply, in the shape the loop already reads
    assert out["content"] == "Checking."
    assert out["tool_calls"][0]["function"]["name"] == "person"
    assert json.loads(out["tool_calls"][0]["function"]["arguments"]) == {
        "name": "Suresh"}
    assert out["usage"]["prompt_tokens"] == 12
    assert out["truncated"] is False


def test_a_model_turn_is_never_the_last_turn(tmp_path):
    """Gemini rejects a request that ends on a model turn."""
    llm, p = _llm(tmp_path)
    msgs = [{"role": "user", "content": "hi"},
            {"role": "assistant", "content": "hello"}]
    _call(llm, p, msgs)
    body = llm._client.calls[0][2]
    assert [c["role"] for c in body["contents"]] == ["user", "model", "user"]
    assert body["contents"][-1]["parts"][0]["text"] == "[continue]"


def test_a_thinking_part_is_not_the_answer(tmp_path):
    body = {"candidates": [{"content": {"parts": [
        {"text": "thinking out loud", "thought": True},
        {"text": "the answer"}]}, "finishReason": "MAX_TOKENS"}],
        "usageMetadata": {"promptTokenCount": 3, "candidatesTokenCount": 9}}
    out = LLM._gemini_result(body)
    assert out["content"] == "the answer"
    assert out["truncated"] is True


def test_off_by_default_so_the_compatible_route_is_untouched(tmp_path):
    llm, p = _llm(tmp_path, native=False, responses=[COMPAT_OK])
    out = _call(llm, p)
    assert llm._client.calls[0][0].endswith("/chat/completions")
    assert out["content"] == "compat"


def test_the_flag_is_off_unless_the_config_asks_for_it(tmp_path):
    """The DEFAULT, which every other test here sets explicitly.

    Flip gemini_native's default to True in config.py and the rest of this
    file still passes, because each of those tests names the flag. So the
    default needs a test that never names it: a config built without the key
    must leave the compatible route in charge, or an edit to the default
    ships the native path to every build with nothing objecting.
    """
    os.environ["K_ONE"] = "sk-test"
    p = Provider(name="gemini",
                 base_url="https://generativelanguage.googleapis.com/v1beta",
                 api_key_env="K_ONE", model="gemini-2.5-flash")
    cfg = Config(telegram_token_env="T", allowed_users=[1], providers=[p],
                 data_dir=str(tmp_path))          # no gemini_native key
    assert cfg.gemini_native is False
    llm = LLM(cfg)
    llm._client = Client([COMPAT_OK])
    out = _call(llm, p)
    assert llm._client.calls[0][0].endswith("/chat/completions")
    assert out["content"] == "compat"


def test_a_rejected_native_shape_is_not_tried_twice(tmp_path):
    """The memory is read, not just written.

    `_no_native` exists so the same rejected shape is not sent again; a test
    that only asserts the set was written would pass even if nothing ever
    consulted it, which is the whole point of the set.
    """
    llm, p = _llm(tmp_path, responses=[Resp(400, {}, "bad shape"),
                                       COMPAT_OK, COMPAT_OK])
    _call(llm, p)                 # native 400, then the compatible route
    _call(llm, p)                 # this one must never go native
    urls = [c[0] for c in llm._client.calls]
    assert sum(1 for u in urls if u.endswith(":generateContent")) == 1
    assert urls[-1].endswith("/chat/completions")


def test_a_rejected_native_shape_falls_back_to_the_compatible_route(tmp_path):
    llm, p = _llm(tmp_path, responses=[Resp(400, {}, "bad shape"), COMPAT_OK])
    out = _call(llm, p)
    assert out["content"] == "compat"
    assert llm._client.calls[0][0].endswith(":generateContent")
    assert llm._client.calls[1][0].endswith("/chat/completions")
    assert "gemini" in llm._no_native       # not tried natively again
