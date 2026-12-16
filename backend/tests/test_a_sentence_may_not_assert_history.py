"""A sentence may not assert history the code did not observe (main 12-17).

Two places read a state and then said what had happened to it. The state is
observed: a path holds nothing, a waiting event has no ending after it. The
history is inferred, and in both cases the code cannot tell the causes apart -
a different data dir, a wiped volume, a folder this process cannot see, or a
completion line lost in the crash all read exactly like the story the sentence
told.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_core import make_app  # noqa: E402


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    said = []

    async def send(t, **kw):
        said.append(str(t))
        return True
    app._send_and_record = send
    app._react_pick = lambda *a, **k: None
    app._record_edit_route = lambda *a, **k: None
    return app, srv, said


def test_a_gone_file_says_the_state_and_not_what_happened(tmp_path):
    app, srv, said = _app(tmp_path)
    path = str(tmp_path / "out" / "budget.csv")
    try:
        asyncio.run(app._say_gone({"path": path}, "change the budget",
                                  {"message_id": 7}, "change"))
    finally:
        srv.stop()
    assert said, "the turn ended with nothing said"
    text = said[0]
    # what the stat established
    assert "budget.csv is no longer on disk" in text, text
    assert "can't change it" in text, text
    # what it did not: the cause, and the history of a file he may have sent
    assert "moved or deleted" not in text, text
    assert "when I saved it" not in text, text
    assert "it was there" not in text.lower(), text
