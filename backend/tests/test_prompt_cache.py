"""Prompt-cache control: the stable prefix is marked cacheable on the
provider that bills for it, and nothing is marked anywhere else.

A cache_control field sent to a route that does not take one is a 400, so the
test pins both halves: anthropic gets the breakpoint on the system prompt and
the last tool, openai gets the same request untouched, and the owner's switch
turns it off everywhere. The text is never changed, only its shape.
"""
import asyncio
import os

from solus.config import Config, Provider
from solus.llm import LLM

SYSTEM = "You are Solus, his agent. " * 20
TOOLS = [
    {"type": "function", "function": {"name": "one", "description": "a",
                                      "parameters": {"type": "object"}}},
    {"type": "function", "function": {"name": "two", "description": "b",
                                      "parameters": {"type": "object"}}},
]


class FakeResp:
    status_code = 200
    text = ""

    def json(self):
        return {"choices": [{"message": {"content": "ok"},
                             "finish_reason": "stop"}], "usage": {}}


class FakeClient:
    """Records the request body the way the wire would see it."""

    def __init__(self):
        self.bodies = []

    async def post(self, url, headers=None, json=None, timeout=None):
        self.bodies.append(json)
        return FakeResp()


def _llm(tmp_path, prompt_cache=True, provider=None):
    os.environ["K_ONE"] = "x"
    p = provider or Provider(name="anthropic",
                             base_url="https://api.anthropic.com/v1",
                             api_key_env="K_ONE", model="claude-x")
    cfg = Config(telegram_token_env="T", allowed_users=[1], providers=[p],
                 data_dir=str(tmp_path), prompt_cache=prompt_cache)
    llm = LLM(cfg)
    fake = FakeClient()
    llm._client = fake
    return llm, p, fake


def _call(llm, p, messages=None, tools=None):
    msgs = messages if messages is not None else [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": "hi"},
    ]
    return asyncio.run(asyncio.wait_for(
        llm._call(p, msgs, tools if tools is not None else TOOLS, 256), 30))


def _marked(body):
    """Every cache_control the body carries, wherever it sits."""
    out = []

    def walk(x):
        if isinstance(x, dict):
            if "cache_control" in x:
                out.append(x["cache_control"])
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(body)
    return out


def test_anthropic_gets_the_breakpoint_on_the_prompt_and_the_tools(tmp_path):
    llm, p, fake = _llm(tmp_path)
    _call(llm, p)
    body = fake.bodies[0]
    assert len(_marked(body)) == 2, _marked(body)
    head = body["messages"][0]
    assert isinstance(head["content"], list)
    assert head["content"][0]["type"] == "text"
    assert head["content"][0]["text"] == SYSTEM       # the words, unchanged
    assert head["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert body["tools"][-1]["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in body["tools"][0]
    assert body["messages"][1] == {"role": "user", "content": "hi"}


def test_another_provider_gets_the_same_request_untouched(tmp_path):
    other = Provider(name="openai", base_url="https://api.openai.com/v1",
                     api_key_env="K_ONE", model="gpt-x")
    llm, p, fake = _llm(tmp_path, provider=other)
    _call(llm, p)
    body = fake.bodies[0]
    assert _marked(body) == []
    assert body["messages"][0]["content"] == SYSTEM


def test_the_switch_turns_it_off_everywhere(tmp_path):
    llm, p, fake = _llm(tmp_path, prompt_cache=False)
    _call(llm, p)
    body = fake.bodies[0]
    assert _marked(body) == []
    assert body["messages"][0]["content"] == SYSTEM


def test_no_system_prompt_means_no_breakpoint_is_invented(tmp_path):
    llm, p, fake = _llm(tmp_path)
    _call(llm, p, messages=[{"role": "user", "content": "hi"}], tools=[])
    body = fake.bodies[0]
    assert _marked(body) == []
    assert body["messages"] == [{"role": "user", "content": "hi"}]


def test_a_system_message_already_in_blocks_keeps_its_blocks(tmp_path):
    llm, p, fake = _llm(tmp_path)
    blocks = [{"type": "text", "text": "first"},
              {"type": "text", "text": "second"}]
    _call(llm, p, messages=[{"role": "system", "content": blocks},
                            {"role": "user", "content": "hi"}],
          tools=TOOLS)
    head = fake.bodies[0]["messages"][0]
    assert [b["text"] for b in head["content"]] == ["first", "second"]
    assert head["content"][0].get("cache_control") is None
    assert head["content"][1]["cache_control"] == {"type": "ephemeral"}


def _config_file(tmp_path, **extra):
    import json
    raw = {"providers": [{"name": "p", "base_url": "https://api.openai.com/v1",
                          "api_key_env": "K_ONE", "model": "m"}],
           "telegram": {"token_env": "T", "allowed_users": [1]},
           "paths": {"data": str(tmp_path)}}
    raw.update(extra)
    path = os.path.join(str(tmp_path), "config.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(raw, f)
    return path


def test_the_switch_is_read_from_his_config_and_defaults_on(tmp_path):
    from solus.config import load
    assert load(_config_file(tmp_path)).prompt_cache is True
    assert load(_config_file(tmp_path, prompt_cache=False)).prompt_cache \
        is False


class RefusingClient:
    """400 on any body carrying a cache breakpoint, 200 without: the shape
    an endpoint that does not take the field answers with."""

    def __init__(self):
        self.bodies = []

    async def post(self, url, headers=None, json=None, timeout=None):
        self.bodies.append(json)
        if _marked(json):
            r = FakeResp()
            r.status_code = 400
            r.text = '{"error":{"message":"cache_control: Extra inputs are not permitted"}}'
            return r
        return FakeResp()


def test_a_refused_breakpoint_costs_one_call_not_the_turn(tmp_path):
    llm, p, _ = _llm(tmp_path)
    client = RefusingClient()
    llm._client = client
    out = _call(llm, p)
    assert out["content"] == "ok"                   # his turn still happened
    assert len(client.bodies) == 2                  # marked, then plain
    assert _marked(client.bodies[0])
    assert _marked(client.bodies[1]) == []
    assert client.bodies[1]["messages"][0]["content"] == SYSTEM
    assert p.name in llm._no_cache
    # and it is never sent there again
    _call(llm, p)
    assert len(client.bodies) == 3
    assert _marked(client.bodies[2]) == []
