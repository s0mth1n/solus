"""A sentence may not assert history the code did not observe (main 12-17).

Two places read a state and then said what had happened to it. The state is
observed: a path holds nothing, a waiting event has no ending after it. The
history is inferred, and in both cases the code cannot tell the causes apart -
a different data dir, a wiped volume, a folder this process cannot see, or a
completion line lost in the crash all read exactly like the story the sentence
told.
"""
import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_core import make_app  # noqa: E402
from solus.agent import (  # noqa: E402
    _ambiguous_artifact_line, _same_name_ambiguity)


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


# ---- a copy we could not read is not a different copy ------------------

def _two(tmp_path, a: bytes, b: bytes, readable: bool = True):
    d1, d2 = tmp_path / "one", tmp_path / "two"
    d1.mkdir()
    d2.mkdir()
    p1, p2 = d1 / "report.pdf", d2 / "report.pdf"
    p1.write_bytes(a)
    p2.write_bytes(b)
    if not readable:
        os.chmod(p1, 0o000)
        os.chmod(p2, 0o000)
    return [str(p1), str(p2)]


def test_identical_copies_are_not_an_ambiguity(tmp_path):
    differ, unreadable = _same_name_ambiguity(_two(tmp_path, b"same", b"same"))
    assert (differ, unreadable) == (False, False)


def test_two_different_copies_say_they_differ(tmp_path):
    differ, unreadable = _same_name_ambiguity(
        _two(tmp_path, b"one", b"another"))
    assert (differ, unreadable) == (True, False)
    line = _ambiguous_artifact_line("report.pdf", unreadable)
    assert "produced different copies" in line, line
    assert "couldn't read them" not in line, line


def test_a_copy_we_could_not_read_is_not_called_a_different_copy(tmp_path):
    """_sha_of returns "" on a failed read, and "" fell through to the path, so
    two identical files this process could not open were held as different work
    and he was told the run produced different copies (main 12-17)."""
    paths = _two(tmp_path, b"same", b"same", readable=False)
    differ, unreadable = _same_name_ambiguity(paths)
    # nothing goes out when we cannot tell them apart - the action is the same
    assert differ is True
    assert unreadable is True
    line = _ambiguous_artifact_line("report.pdf", unreadable)
    assert "couldn't read them to compare" in line, line
    assert "produced different copies" not in line, line


def test_the_run_marks_a_copy_it_could_not_read(tmp_path):
    """The producer, not just the helper: the flag the delivery sentence reads
    has to be set by the run that could not compare the copies."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("Report", "fix report.csv", origin_msg=1)
    app.store.kv_set("origin_text",
                     json.dumps({str(tid): "fix the report.csv"}))
    d1, d2 = tmp_path / "one", tmp_path / "two"
    d1.mkdir()
    d2.mkdir()
    paths = []
    for d in (d1, d2):
        p = d / "report.csv"
        p.write_bytes(b"a,b\n1,2\n")
        paths.append(str(p))
    for p in paths:
        os.chmod(p, 0o000)
    res = {"ok": True, "files": list(paths), "text": "done"}
    try:
        app._assemble_deliverables(tid, res)
    finally:
        srv.stop()
    assert res.get("ambiguous_artifact") == "report.csv", res
    assert res.get("ambiguous_unreadable") is True, res
