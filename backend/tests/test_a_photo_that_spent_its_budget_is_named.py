"""A photo the reader thought about and never answered is named as that.

The payload the photos lane captured (and the model layer now fails on): HTTP
200, content null, reasoning_content 2846 chars holding the whole answer,
finish_reason "length", 700 of 700 completion tokens spent on reasoning.

The model layer is fixed - that failure is raised instead of returned as an
empty reply. This pins the other half, the wrapper between the model and him:
before this, the turn fell through to the generic "I couldn't read that image
this time ... Send it again" line, which is the wrong instruction, because
the same photo will do the same thing. The reason was in the failure all
along and he was told none of it.
"""
import asyncio

import httpx

from test_core import make_app, _tiny_png

REAL_BODY = {
    "id": "chatcmpl-d74e4171-5659-4478-ab67-b2feabcaa96b",
    "choices": [{
        "index": 0,
        "message": {
            "content": None, "refusal": None, "role": "assistant",
            "reasoning_content": "R" * 2846,
            "finish_reason": "length", "logprobs": None,
        },
        "finish_reason": "length",
    }],
    "created": 1797484072,
    "model": "private/nvidia/nemotron-3.5-super-120b-a12b",
    "object": "chat.completion",
    "usage": {"prompt_tokens": 1326, "completion_tokens": 700,
              "total_tokens": 2026,
              "completion_tokens_details": {"reasoning_tokens": 700}},
}


def _wired(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "unused"}])
    app._extra_tools = []
    app._wire_modules()
    for pr in app.cfg.providers:
        pr.vision = True
    app.llm._eyes = {p.name: True for p in app.cfg.providers}
    app.llm._client = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json=REAL_BODY)))
    return app, srv


def test_a_photo_the_reader_only_thought_about_says_so(tmp_path):
    app, srv = _wired(tmp_path)
    try:
        p = tmp_path / "photo.png"
        p.write_bytes(_tiny_png(400, 300))
        asyncio.run(app.handle({"text": "what does this page say?",
                                "message_id": -11, "source": "app",
                                "photo_file_id": "app:" + str(p)}))
        said = " ".join(b for k, b in app.tg.sent if k == "text")
        assert "whole token budget thinking" in said, said
        # not the generic reader-failed line, which tells him to send the
        # same photo again
        assert "the image reader failed on it" not in said, said
    finally:
        srv.stop()
