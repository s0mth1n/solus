"""A fabricated identifier is reported, never quietly removed.

His rule from 12-09: trimming a delivered file without asking is "very bad".
The grounding check used to rewrite the file in place before sending it. Now
the file goes out exactly as the worker wrote it, and the delivery says what
was found, so he decides.
"""
import os

from test_core import make_app

BODY = "# Summary\nCall me on 020 7946 0958.\n"
CLEAN = "# Summary\nThe pricing tiers are in the table.\n"


def _app(tmp_path):
    return make_app(tmp_path, {"worker": [], "front": []})


def _stripper(monkeypatch):
    from solus import agent as A

    def fake(text, led, live):
        # what the strip would have removed: the phone number
        out = text.replace("020 7946 0958", "")
        return out, (0 if out == text else 1)
    monkeypatch.setattr(A, "_cut_unbacked_contacts", fake, raising=False)


def test_a_fabricated_identifier_is_delivered_as_written_with_a_warning(
        tmp_path, monkeypatch):
    app, srv = _app(tmp_path)
    try:
        path = tmp_path / "out" / "w1" / "summary.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(BODY)
        _stripper(monkeypatch)
        assert app._ground_deliverable(str(path), 7) is True
        # THE FILE IS UNTOUCHED: not one byte of it changed
        assert path.read_text() == BODY
        note = (app.__dict__.get("_ground_notes") or {}).get(7, "")
        assert "summary.md" in note, note
        assert "020" in note, note
        assert "nowhere in your own data" in note, note
        assert "say strip it" in note, note
    finally:
        srv.stop()


def test_a_clean_file_gets_no_warning_and_is_untouched(tmp_path, monkeypatch):
    app, srv = _app(tmp_path)
    try:
        path = tmp_path / "out" / "w1" / "summary.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(CLEAN)
        _stripper(monkeypatch)
        assert app._ground_deliverable(str(path), 8) is True
        assert path.read_text() == CLEAN
        assert not (app.__dict__.get("_ground_notes") or {}).get(8)
    finally:
        srv.stop()
