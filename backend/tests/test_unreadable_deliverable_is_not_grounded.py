"""A deliverable the check could not read has not passed it (issue #181).

_ground_deliverable returned True on OSError, so a text file that could not be
read was treated as grounded and a file full of unbacked names went out with the
check silently skipped. It now answers one of three things - ok, gaps,
unreadable - and the unreadable case says so in the trace and in the note he
reads after the file.
"""

import builtins

from test_fixes import make_app


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    return app, srv


def test_a_file_that_cannot_be_read_is_not_a_pass(tmp_path, monkeypatch):
    app, srv = _app(tmp_path)
    try:
        path = tmp_path / "summary.md"
        path.write_text("Gemini 3.8 Flash is the newest model.\n",
                        encoding="utf-8")
        real = builtins.open

        def boom(p, *a, **k):
            if str(p) == str(path):
                raise PermissionError(13, "Permission denied")
            return real(p, *a, **k)

        monkeypatch.setattr(builtins, "open", boom)
        got = app._ground_deliverable(str(path), 7)
        assert got is False, "an unreadable file passed the check"
        note = (app.__dict__.get("_ground_notes") or {}).get(7, "")
        assert "could not be read" in note
        assert "nothing in it has been checked" in note
    finally:
        srv.stop()


def test_a_readable_file_with_no_gaps_still_passes(tmp_path):
    app, srv = _app(tmp_path)
    try:
        path = tmp_path / "howto.md"
        path.write_text("To water the plants, use the blue can.\n",
                        encoding="utf-8")
        assert app._ground_deliverable(str(path), 8) is True
        assert not (app.__dict__.get("_ground_notes") or {}).get(8)
    finally:
        srv.stop()


def test_a_readable_file_with_an_unbacked_name_says_so(tmp_path):
    app, srv = _app(tmp_path)
    try:
        path = tmp_path / "summary.md"
        # a URL is what makes the file carry web facts at all: without one it
        # is a how-to built from what it already knew and has nothing to check
        path.write_text("The newest model is Gemini 3.8 Flash "
                        "(https://example.com/blog).\n", encoding="utf-8")
        assert app._ground_deliverable(str(path), 9) is True
        note = (app.__dict__.get("_ground_notes") or {}).get(9, "")
        assert "nothing this job read backs" in note, note
    finally:
        srv.stop()
