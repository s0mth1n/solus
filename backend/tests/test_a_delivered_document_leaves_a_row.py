"""A document that went leaves exactly one row, naming the name he read.

Measured before the fix (main 12-17): a document delivered with an answer left
only the prose answer in the message table, a refused one left no claim of a
file (right) and a document sent from a lane left NOTHING durable at all,
because the map that tracked it was in memory and popped.

The row is its own table, so nothing that reads the conversation for what he
was told picks a document up as a sentence.
"""
import os

from test_core import make_app, run


def _file(app, tid, name="report.md",
          body="# Report\nThe numbers are in the table.\n"):
    d = os.path.join(app.cfg.data_dir, "out", f"w{tid}")
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, name)
    with open(p, "w", encoding="utf-8") as fh:
        fh.write(body)
    return p


class Recorder:
    """Remembers the name the transport was actually handed."""

    def __init__(self, app):
        self.app = app
        self.names = []
        real = app.tg.send_document

        async def send_document(path, caption="", name=None):
            self.names.append(str(name if name is not None else caption))
            return await real(path, caption=caption, name=name)
        app.tg.send_document = send_document


def _rows(app):
    return app.store.db.execute(
        "SELECT kind, name, path, mid FROM sent_files ORDER BY id").fetchall()


def test_a_delivered_document_leaves_one_row_naming_what_went(tmp_path):
    """The name is the one he read, not the worker's path."""
    app, srv = make_app(tmp_path, [])
    try:
        app.cfg.quiet_start = app.cfg.quiet_end = 0
        tid = app.store.task_create("the report", "make the report")
        p = _file(app, tid)                       # worker wrote report.md
        rec = Recorder(app)
        run(app._deliver({"task_id": tid, "ok": True,
                          "text": "Here is the report.", "files": [p]}))
        rows = _rows(app)
        assert len(rows) == 1, rows
        kind, name, path, mid = rows[0]
        assert kind == "document", rows
        # what he was handed, not what the worker wrote
        assert name == rec.names[0], (name, rec.names)
        assert name.endswith(".pdf"), rows
        assert name != "report.md", rows
        # and it is not prose: the message table holds the answer only
        said = [str(r["content"]) for r in app.store.db.execute(
            "SELECT content FROM messages ORDER BY id")]
        assert not any("sent_files" in t for t in said)
        assert len(said) == 1, said
        assert "report.md" not in " ".join(said), said
    finally:
        srv.stop()


def test_a_refused_document_leaves_no_row(tmp_path):
    app, srv = make_app(tmp_path, [])
    try:
        app.cfg.quiet_start = app.cfg.quiet_end = 0

        async def refuse(path, caption="", name=None):
            return False
        app.tg.send_document = refuse
        tid = app.store.task_create("the report", "make the report")
        p = _file(app, tid)
        run(app._deliver({"task_id": tid, "ok": True,
                          "text": "Here is the report.", "files": [p]}))
        assert _rows(app) == []
        row = app.store.db.execute(
            "SELECT files, delivered FROM tasks WHERE id=?", (tid,)).fetchone()
        # no file claimed: the answer was delivered, the document was not
        assert not (row["files"] or "").strip("[] "), row["files"]
    finally:
        srv.stop()


def test_a_lane_sent_document_leaves_a_row_too(tmp_path):
    """The case this row exists for: no funnel, no task, nothing before."""
    app, srv = make_app(tmp_path, [])
    try:
        app.cfg.quiet_start = app.cfg.quiet_end = 0
        tid = app.store.task_create("the report", "make the report")
        p = _file(app, tid)
        rec = Recorder(app)
        run(app._deliver_files([p], 501, title="Report"))
        rows = _rows(app)
        assert len(rows) == 1, rows
        kind, name, path, mid = rows[0]
        assert name == rec.names[0], (name, rec.names)   # the name he read
        assert str(mid) == "501", rows
        # and "what did you send me" can now answer it
        assert [r["name"] for r in app.store.files_sent(mid=501)] == \
            [rec.names[0]]
    finally:
        srv.stop()


def test_the_row_is_not_read_back_as_something_he_was_told(tmp_path):
    """A document is not prose: the conversation readers never see it."""
    app, srv = make_app(tmp_path, [])
    try:
        app.cfg.quiet_start = app.cfg.quiet_end = 0
        tid = app.store.task_create("the report", "make the report")
        p = _file(app, tid)
        run(app._deliver_files([p], 502, title="Report"))
        hist = [str(r["content"]) for r in app.store.history("chat", 20)]
        assert hist == [], hist
        assert app.store.last_assistant("chat") in (None, ""), \
            app.store.last_assistant("chat")
    finally:
        srv.stop()


def test_a_relayed_file_does_not_follow_one_the_delivery_already_sent(tmp_path):
    """One file for one task reaches him once and leaves one row, whichever
    of the two senders runs first.

    Two paths send a task's file: the delivery of the task's files
    (_deliver_files) and the relay of a worker's own send_document
    (_relay_worker_event -> _say_document). The record is what tells them
    apart, and it could not: the delivery wrote its row with no task_id while
    the read side (store.file_was_sent) scopes by task_id, so neither side
    could see the other's row. Measured on main 12-20 with the delivery first:
    the file goes out twice and two rows stand behind it, which is the red
    tests/test_e2e.py::test_delegate_worker_file_delivery carries on CI (two
    rows, one send, one timestamp - the delivery's row and the relay's).
    """
    app, srv = make_app(tmp_path, [])
    try:
        app.cfg.quiet_start = app.cfg.quiet_end = 0
        tid = app.store.task_create("the notes", "write the notes")
        p = _file(app, tid, name="notes.txt", body="the numbers\n")
        rec = Recorder(app)
        run(app._deliver({"task_id": tid, "ok": True,
                          "text": "Here are the notes.", "files": [p]}))
        assert len(rec.names) == 1, rec.names
        run(app._relay_worker_event(tid, {"kind": "doc", "path": p,
                                          "caption": "", "name": "notes.txt"}))
        rows = _rows(app)
        assert len(rows) == 1, rows
        assert len(rec.names) == 1, rec.names
    finally:
        srv.stop()
