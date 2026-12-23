"""The sentence he would actually say, driven through the front door.

main 12-17: the judgement was not to write an ask predicate for edits, because a
predicate nothing calls is dead code dressed as a fix. This is the measurement
that judgement rests on - the tools are offered on the turn his sentence makes,
and a call to the edit tool goes all the way through the real impl.

What it cannot measure: which tool the MODEL picks. The harness here scripts the
reply, so the choice is the script's. A live-model choice test is not in this
suite, and this file says so rather than implying otherwise.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from stick import docread, slidewrite  # noqa: E402
from test_core import make_app, run  # noqa: E402


def _tool_names(body) -> set:
    names = set()

    def walk(node):
        if isinstance(node, dict):
            if isinstance(node.get("name"), str):
                names.add(node["name"])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(body.get("tools") or [])
    return names


def test_the_front_turn_does_not_offer_the_file_tools(tmp_path):
    """MEASURED, and it is not what I expected: the front turn is offered 33
    tools and edit_document is not among them. The file tools live in the
    worker's toolset, so "the model picks the right one" can only be measured
    on a worker turn - which is the next case. This one pins the shape so
    nobody adds the file tools to the front by accident."""
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    run(app.handle({"text": "add a slide to the deck I sent you",
                    "message_id": -31, "source": "app"}))
    assert srv.requests, "the turn never reached the model"
    names = _tool_names(srv.requests[0])
    assert "edit_document" not in names, sorted(names)
    assert "slides" not in names, sorted(names)


def test_a_worker_turn_is_offered_the_edit_tool_and_uses_it(tmp_path):
    """The lane that has the capability: the front delegates, the worker is
    offered edit_document, and the deck on disk gains the slide."""
    import asyncio
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    out = os.path.join(app.cfg.data_dir, "out")
    os.makedirs(out, exist_ok=True)
    deck = os.path.join(out, "deck.pptx")
    assert slidewrite.write_pptx(deck, "Q3 plan",
                                 "Q3 plan\n---\nRevenue\n- up 12%")["ok"]
    app, srv = make_app(tmp_path, {
        "front": [
            {"tool_calls": [("delegate_task", {
                "title": "add a slide",
                "brief": "add a slide to the deck he sent"})]},
            {"content": "on it"}],
        "worker": [
            {"tool_calls": [("edit_document", {
                "path": deck, "content": "Risks\n- hiring"})]},
            {"content": "Added.\nSTATUS: DONE"}],
    })

    async def go():
        d = asyncio.ensure_future(app._delivery_loop())
        try:
            await app.handle({"text": "add a slide to the deck I sent you",
                              "message_id": -33, "source": "app"})
            for _ in range(200):
                r = app.store.db.execute(
                    "SELECT status FROM tasks WHERE id=1").fetchone()
                if r and r["status"] in ("done", "failed", "blocked"):
                    break
                await asyncio.sleep(0.05)
        finally:
            d.cancel()

    run(asyncio.wait_for(go(), timeout=60))
    offered = [_tool_names(b) for b in srv.requests]
    assert any("edit_document" in names for names in offered), (
        "no model call was offered the edit tool")
    text = docread.extract_text(deck)
    assert "Risks" in text and "hiring" in text, text


def test_a_call_to_the_edit_tool_appends_the_slide_for_real(tmp_path):
    """Scripted, so it proves the path rather than the choice: the real tool
    impl, the real confinement, the real checkpoint, the real file."""
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    out = os.path.join(app.cfg.data_dir, "out")
    os.makedirs(out, exist_ok=True)
    deck = os.path.join(out, "deck.pptx")
    assert slidewrite.write_pptx(deck, "Q3 plan",
                                 "Q3 plan\n---\nRevenue\n- up 12%")["ok"]
    app, srv = make_app(tmp_path, [
        {"tool_calls": [("edit_document", {"path": deck,
                                           "content": "Risks\n- hiring"})]},
        {"content": "Added."},
    ])
    run(app.handle({"text": "add a slide to the deck I sent you",
                    "message_id": -32, "source": "app"}))
    text = docread.extract_text(deck)
    assert "Risks" in text and "hiring" in text, text
    assert "Revenue" in text, text
