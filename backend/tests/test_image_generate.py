"""An image_generate tool on a provider that needs no key (COMPARISON row 72).

Red on main before this row, measured two ways:
- the registry had no `image_generate` at all, so a turn that asks for a
  picture had nothing to call;
- a turn whose model asks for it therefore ended with no file.

The provider is Pollinations: no account, no key, free, and its free tier
allows ONE image every 45 seconds per network. Measured on his box 12-16:
HTTP 200 with a real JPEG, then 402 FREE_LIMIT on a second call inside the
window. So the behaviour that matters as much as the image is what happens on
that second call: it must be a wait he can act on, not a provider error and
not a retry loop.
"""
import asyncio
import base64
import json
import os

from test_core import make_app, run, turns_called
import solus.tools as T

# a real 1x1 JPEG, so the test writes the same kind of bytes the provider does
_JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQEAYABgAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRof"
    "Hh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAABAAEBAREA/8QAFAAB"
    "AAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AKp//2Q==")


class _Resp:
    def __init__(self, status, body, ctype="image/jpeg"):
        self.status_code = status
        self.content = body
        self.headers = {"content-type": ctype}


def _stub(monkeypatch, responses):
    """Serve the given responses in order and count the calls."""
    calls = []

    async def fake(url, timeout=15):
        calls.append(url)
        return responses[min(len(calls) - 1, len(responses) - 1)]
    monkeypatch.setattr(T, "_get_with_retry", fake)
    return calls


def test_the_registry_exposes_image_generate(tmp_path):
    names = {t["function"]["name"]: t for t in T.WORKER_TOOLS}
    assert "image_generate" in names, sorted(names)
    spec = names["image_generate"]["function"]["parameters"]
    assert spec["required"] == ["prompt"], spec
    assert "aspect_ratio" in spec["properties"], spec
    assert "count" in spec["properties"], spec
    # a parameter the provider cannot honour is not offered
    assert "reference_images" not in spec["properties"], spec
    # the spec is no use without the dispatch that runs it
    assert T._IMPLS.get("image_generate") is T._image_generate, \
        "the spec has no implementation behind it"


def test_a_turn_that_asks_for_an_image_ends_with_a_file(tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, {
        "front": [{"tool_calls": [("delegate_task", {
            "title": "a red fox at dusk",
            "brief": "Make an image of a red fox at dusk and deliver it."})]},
            {"content": "On it."}],
        "worker": [{"tool_calls": [("image_generate", {
            "prompt": "a red fox at dusk", "aspect_ratio": "1:1"})]},
            {"content": "made it"},
            {"tool_calls": [("file_done", {"path": "image-1.jpg"})]},
            {"content": "done"}]})
    calls = _stub(monkeypatch, [_Resp(200, _JPEG)])
    out = os.path.join(app.cfg.data_dir, "out")

    async def go():
        # ONE loop: the front turn returns once it has delegated, and the
        # worker builds on the same loop, so the wait has to live here too
        await app.handle({"text": "make me a picture of a red fox at dusk",
                          "message_id": 1})
        for _ in range(300):
            if os.path.isdir(out) and [f for f in os.listdir(out)
                                       if f.endswith(".jpg")]:
                return
            await asyncio.sleep(0.05)
    run(go())
    # the front door decides this turn before the model: the scripted
    # front lane is never entered (scripts/script_inventory.py)
    assert turns_called(srv) == {}, turns_called(srv)
    srv.stop()
    made = [os.path.join(dp, f) for dp, _d, fs in os.walk(app.cfg.data_dir)
            for f in fs if f.endswith(".jpg")]
    assert calls, "the tool never reached the provider"
    assert made, "no image file was produced"
    # the worker writes into its own scratch and file_done delivers it, so the
    # proof is the file's bytes and the photo that reached him
    assert open(made[0], "rb").read() == _JPEG
    assert any(k == "photo" for k, _v in app.tg.sent), app.tg.sent


def test_a_rate_limited_slot_is_a_wait_not_an_error(tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, {"front": [{"content": "x"}],
                                   "worker": [{"content": "x"}]})
    body = json.dumps({"status": 402, "success": False, "error": {
        "code": "FREE_LIMIT",
        "message": "Free limit reached: 1 image every 45 seconds per "
                   "network. Retry after 40s."}}).encode()
    calls = _stub(monkeypatch, [_Resp(402, body, "application/json")])
    ctx = type("C", (), {"data_path": lambda self, p: os.path.join(
        app.cfg.data_dir, p), "files": []})()
    line = run(T._image_generate({"prompt": "a red fox"}, ctx, app))
    srv.stop()
    assert len(calls) == 1, f"it retried a refused slot {len(calls)} times"
    assert "45 seconds" in line, line
    assert "error" not in line.lower(), line
    assert not os.path.isdir(os.path.join(app.cfg.data_dir, "out")) or \
        not [f for f in os.listdir(os.path.join(app.cfg.data_dir, "out"))
             if f.endswith(".jpg")]


def test_a_busy_provider_is_a_wait_too(tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, {"front": [{"content": "x"}],
                                   "worker": [{"content": "x"}]})
    body = json.dumps({"status": 503, "error": {
        "code": "SERVICE_UNAVAILABLE",
        "message": "The Classic API is at its limit right now."}}).encode()
    _stub(monkeypatch, [_Resp(503, body, "application/json")])
    ctx = type("C", (), {"data_path": lambda self, p: os.path.join(
        app.cfg.data_dir, p), "files": []})()
    line = run(T._image_generate({"prompt": "a red fox"}, ctx, app))
    srv.stop()
    assert "at its limit" in line, line
    assert "error" not in line.lower(), line


def test_an_empty_prompt_is_refused_plainly(tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, {"front": [{"content": "x"}],
                                   "worker": [{"content": "x"}]})
    calls = _stub(monkeypatch, [_Resp(200, _JPEG)])
    ctx = type("C", (), {"data_path": lambda self, p: os.path.join(
        app.cfg.data_dir, p), "files": []})()
    line = run(T._image_generate({"prompt": "   "}, ctx, app))
    srv.stop()
    assert line.startswith("error:"), line
    assert not calls, "it called the provider with no prompt"


def test_a_second_image_waits_its_slot(tmp_path, monkeypatch):
    """The branch that runs when he asks for four images. The slot is the
    provider's 45 seconds, so it is a setting: here it is one second, and the
    test proves the spacing happens rather than that a comment says it does."""
    app, srv = make_app(tmp_path, {"front": [{"content": "x"}],
                                   "worker": [{"content": "x"}]})
    app.cfg.image_slot_s = 1
    calls = _stub(monkeypatch, [_Resp(200, _JPEG), _Resp(200, _JPEG)])
    ctx = type("C", (), {"data_path": lambda self, p: os.path.join(
        app.cfg.data_dir, p), "files": []})()
    import time as _t
    t0 = _t.monotonic()
    line = run(T._image_generate({"prompt": "a red fox", "count": 2}, ctx, app))
    elapsed = _t.monotonic() - t0
    srv.stop()
    assert len(calls) == 2, calls
    assert len([f for f in ctx.files if f.endswith(".jpg")]) == 2, ctx.files
    # BOTH BOUNDS, and each proves a different thing. >= 1.0 is the slot the
    # setting asks for: the spacing happened. < 5 is the setting being READ at
    # all: the code this commit replaces sleeps its hardcoded 46 seconds,
    # which passes a lower bound on its own - that test proves a sleep exists,
    # not that it reads cfg.image_slot_s.
    assert elapsed >= 1.0, f"the second call did not wait its slot: {elapsed:.2f}s"
    assert elapsed < 5.0, (
        f"it slept {elapsed:.2f}s for a one-second slot, so it did not read "
        "image_slot_s")
    assert "made " in line and "error" not in line.lower(), line
