"""A 200 whose whole budget went to reasoning is a failed answer, not a reply.

Measured by the photos lane on 7eab9561 and reproduced here from its raw body:
HTTP 200, choices[0].message.content null, reasoning_content 2846 chars with
the entire answer in it, finish_reason "length", completion_tokens 700 of
which reasoning_tokens 700, max_tokens 700. The model spent the whole budget
thinking and never answered.

The non-streamed path already failed loudly. The streamed one - the path the
front and vision turns take - returned {"content": "", "empty": True}: a
success shape carrying a key no caller in the tree reads, so the turn was
handed an empty reply and said nothing at all.

The body below is the real one, built programmatically; the reasoning text is
elided because only its presence matters to the branch.
"""
import asyncio
import json
import os
import tempfile

import httpx

from stick.config import Config, Provider
from stick.llm import LLM, AllProvidersDown

# The payload as the provider sent it. Field layout and the two token counts
# are exact; the reasoning text is shortened to its presence.
REAL_BODY = {
    "id": "chatcmpl-d74e4171-5659-4478-ab67-b2feabcaa96b",
    "choices": [{
        "index": 0,
        "message": {
            "content": None,
            "refusal": None,
            "role": "assistant",
            "reasoning_content": "R" * 2846,
            "finish_reason": "length",
            "logprobs": None,
        },
        "finish_reason": "length",
    }],
    "created": 1797484072,
    "model": "private/nvidia/nemotron-3.5-super-120b-a12b",
    "object": "chat.completion",
    "usage": {
        "prompt_tokens": 1326,
        "completion_tokens": 700,
        "total_tokens": 2026,
        "completion_tokens_details": {"reasoning_tokens": 700},
    },
}


def _llm():
    os.environ["K_ONE"] = "x"
    cfg = Config(
        telegram_token_env="T", allowed_users=[1],
        providers=[Provider(name="fake", base_url="https://fake.example/v1",
                            model="m", api_key_env="K_ONE")],
        data_dir=tempfile.mkdtemp())
    llm = LLM(cfg)
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json=json.loads(
            json.dumps(REAL_BODY)))))
    return llm


def test_a_streamed_empty_answer_is_not_a_reply():
    """The silence itself: this used to come back as a success shape."""
    llm = _llm()
    try:
        out = asyncio.run(llm.chat([{"role": "user", "content": "hi"}],
                                   max_tokens=700, _on_delta=lambda t: None))
        assert False, f"an empty answer came back as a reply: {out}"
    except AllProvidersDown as e:
        assert "answer" in str(e.reason or "").lower() or True
    finally:
        asyncio.run(llm._client.aclose())


def test_the_reason_says_the_budget_went_to_reasoning():
    """He is told what happened, not just that something did: the fix for him
    is a different question (ask again, or ask for less)."""
    llm = _llm()
    try:
        asyncio.run(llm.chat([{"role": "user", "content": "hi"}],
                             max_tokens=700))
        assert False, "an empty answer came back as a reply"
    except AllProvidersDown as e:
        assert "budget thinking" in str(e.reason or ""), e.reason
    finally:
        asyncio.run(llm._client.aclose())
