"""What Stick sends out is a document he can open, and only from its own
folder.

Every path that reaches the delivery step came from a worker's report or a
tool, so a path outside the app's data folder is a mistake or a bad
instruction. Sending it would post whatever it happens to be; skipping it in
silence would leave him waiting for a file that never came. It is refused in
one plain sentence, and a legitimate file still goes through as a document
with a name he can read.
"""

import os
import tempfile

from test_core import make_app, run


def outside_dir():
    """A folder that is not the app's own data folder: make_cfg makes the
    data folder the test's tmp_path, so the file has to sit elsewhere."""
    return tempfile.mkdtemp()


def deliver(app, paths, title=""):
    return run(app._deliver_files(list(paths), reply_to=1, title=title))


def said(app):
    return [b for k, b in app.tg.sent if k == "text"]


def sent_docs(app):
    return [b for k, b in app.tg.sent if k == "doc"]


def test_a_path_outside_the_workspace_is_refused_in_plain_words(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    secret = os.path.join(outside_dir(), "secret.txt")
    open(secret, "w").write("the api key is hunter2")
    try:
        out = deliver(app, [secret])
    finally:
        srv.stop()
    assert out == [], out
    assert sent_docs(app) == [], app.tg.sent
    line = said(app)[0]
    assert "secret.txt" in line, line
    assert "outside the folder I work in" in line, line
    assert "hunter2" not in line, line


def test_a_symlink_inside_the_workspace_that_escapes_is_refused(tmp_path):
    """The string is inside the folder; the file it points at is not."""
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    out_dir = os.path.join(str(app.cfg.data_dir), "out")
    os.makedirs(out_dir, exist_ok=True)
    target = os.path.join(outside_dir(), "secret.txt")
    open(target, "w").write("the api key is hunter2")
    link = os.path.join(out_dir, "report.pdf")
    os.symlink(target, link)
    try:
        out = deliver(app, [link])
    finally:
        srv.stop()
    assert out == [], out
    assert sent_docs(app) == [], app.tg.sent
    assert "outside the folder I work in" in said(app)[0], said(app)


def test_a_real_file_in_the_workspace_goes_out_as_a_document(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    out_dir = os.path.join(str(app.cfg.data_dir), "out")
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, "freight-report.pdf")
    with open(path, "wb") as f:
        f.write(b"%PDF-1.4\n% a real little file\n")
    try:
        out = deliver(app, [path])
    finally:
        srv.stop()
    assert out == [path], out
    assert sent_docs(app) == [path], app.tg.sent
    # and the name he reads is the readable one, not a scratch name
    caption = getattr(app.tg, "captions", [""])[-1]
    assert "freight" in caption.lower(), caption


def test_a_file_in_the_workspace_that_is_gone_is_still_said(tmp_path):
    """The refusal is new; the older honest failures must keep working."""
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    missing = os.path.join(str(app.cfg.data_dir), "out", "never-there.pdf")
    try:
        out = deliver(app, [missing])
    finally:
        srv.stop()
    assert out == [], out
    assert "isn't there any more" in said(app)[0], said(app)
