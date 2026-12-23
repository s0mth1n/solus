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
    from stick import agent as A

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


def test_the_warning_reaches_him_once_after_the_file_and_the_bytes_hold(
        tmp_path):
    """End to end through the real delivery funnel (main 12-17).

    A unit test on _ground_deliverable proves the note is recorded; it says
    nothing about whether he ever sees it, or where in the delivery it lands.
    This drives _deliver, the way a finished job does, and reads what actually
    went out: the document, then one warning, in that order, and the file on
    disk is still the worker's bytes.
    """
    from test_core import run

    app, srv = make_app(tmp_path, [])
    try:
        app.cfg.quiet_start = app.cfg.quiet_end = 0      # not his night
        tid = app.store.task_create(
            "model list file", "make me a file listing the model names")
        d = os.path.join(app.cfg.data_dir, "out", f"w{tid}")
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, "summary.txt")
        BODY = ("Gemini 3.8 Flash is the fastest free one.\n\n"
                "Sources: https://medium.com/@x/top-free-llms\n")
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(BODY)
        run(app._deliver({"task_id": tid, "ok": True,
                          "text": "Here is the model list file.",
                          "files": [p]}))
        # the file he has is the worker's, byte for byte
        with open(p, "r", encoding="utf-8") as fh:
            assert fh.read() == BODY
        kinds = [k for k, _ in app.tg.sent]
        docs = [i for i, (k, v) in enumerate(app.tg.sent)
                if k == "doc" and str(v).endswith("summary.txt")]
        notes = [(i, v) for i, (k, v) in enumerate(app.tg.sent)
                 if k == "text" and "3.8 Flash" in str(v)
                 and "say strip it" in str(v)]
        assert docs, app.tg.sent
        assert len(notes) == 1, notes            # said once, not per file
        assert notes[0][0] > docs[0], app.tg.sent  # and after the file
        assert "summary.txt" in notes[0][1], notes[0][1]
        assert "doc" in kinds
    finally:
        srv.stop()
