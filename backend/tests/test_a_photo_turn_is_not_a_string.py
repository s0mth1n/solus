"""A photo turn's content is a list of parts, not a string (12-17).

main broke every photo turn: the ask-side rule called
_names_tool_work(user_content), and once a photo is attached the turn's own
content is a list of parts, so it raised AttributeError before the model was
called and he got "something broke on my side. try again?" for every photo.
Every probe and every branch test used a string, which is exactly why nothing
caught it: the rule was tested only in the shape that cannot fail.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from solus import agent as agentmod  # noqa: E402
from test_core import make_app, run, TINY_PNG  # noqa: E402


def test_the_predicate_takes_a_list_and_a_none():
    """The function, not the path: a list of parts, a None, and a list with a
    non-string in it all answer False rather than raising."""
    assert agentmod._names_tool_work(None) is False
    assert agentmod._names_tool_work(["what is in this photo"]) is False
    # the answer is not the point here and must not be pinned: what the
    # vocabulary calls tool work changes as the registry and the intent verbs
    # change ("remind" became one on 12-17), and a test that pinned it would
    # go red for a correct change. What must hold is that a list is walked
    # rather than assumed to be a string.
    assert agentmod._names_tool_work(["remind me to call", None, 5]) in (True, False)
    assert agentmod._names_tool_work("what is in this photo") in (True, False)


def test_a_photo_turn_reaches_the_model(tmp_path):
    """The path he actually takes: an app attachment that is an image. Red
    with the string assumption in _names_tool_work - the turn raises before
    the model is called and nothing is sent."""
    app, srv = make_app(tmp_path, [{"content": "A whiteboard with GATE 4."}])
    p = tmp_path / "whiteboard.png"
    p.write_bytes(TINY_PNG)
    app.cfg.providers[0].vision = True
    app.llm._eyes = {pr.name: True for pr in app.cfg.providers}
    run(app.handle({"text": "what is in this photo?", "message_id": -11,
                    "source": "app",
                    "app_attachments": [{"name": "whiteboard.png",
                                         "mime": "image/png",
                                         "path": str(p)}]}))
    assert srv.requests, "the turn never reached the model"
    assert any(k == "text" for k, _ in app.tg.sent), (
        "nothing was sent back: " + repr(app.tg.sent))
