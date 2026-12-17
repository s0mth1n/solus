"""The /voice command (row 73 of docs/COMPARISON.md).

The policy half of the row is tested - test_reply_in_kind.py and
test_voice8.py::test_policy_matrix decide what a mode means. The command that
SETS the mode had no test at all: grep '"/voice"' in tests/ found nothing, so
the one line that writes the setting and the three words it accepts were
uncovered. That is the shape that shows up six months later as "voice replies
came back on by themselves".

Every case drives app._command, the same dispatch a typed message reaches, and
then reads the value back from the store the reply path reads
(agent.py:18902, `mode = self.store.kv_get("voice_out")`), not from the
command's own echo.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from test_core import make_app, run  # noqa: E402


def _app(tmp_path):
    return make_app(tmp_path, {"front": [], "worker": []})


def _said(app):
    return [b for k, b in app.tg.sent if k == "text"][-1]


def test_the_voice_command_sets_the_mode_the_reply_path_reads(tmp_path):
    app, srv = _app(tmp_path)
    try:
        # off, and the line says which mode is now in force
        run(app._command("/voice off", {"message_id": 1}))
        assert app.store.kv_get("voice_out") == "off", app.store.kv_get(
            "voice_out")
        assert _said(app).startswith("Voice replies: off."), _said(app)

        # always is the third word, not a synonym for on
        run(app._command("/voice always", {"message_id": 2}))
        assert app.store.kv_get("voice_out") == "always"
        assert _said(app).startswith("Voice replies: always."), _said(app)

        # bare /voice reports and changes nothing
        run(app._command("/voice", {"message_id": 3}))
        assert app.store.kv_get("voice_out") == "always", (
            "a bare /voice changed the mode")
        assert _said(app).startswith("Voice replies: always."), _said(app)

        # an argument that is not one of the three is ignored rather than
        # stored, so a typo cannot silence him
        run(app._command("/voice maybe", {"message_id": 4}))
        assert app.store.kv_get("voice_out") == "always", (
            "an unknown argument was written as a mode")
        assert _said(app).startswith("Voice replies: always."), _said(app)
    finally:
        srv.stop()


def test_the_mode_survives_a_restart(tmp_path):
    """A mode that lasts the turn is not a setting. Same data directory, a
    brand new app: the reply path has to read the mode it was left in."""
    app, srv = _app(tmp_path)
    try:
        run(app._command("/voice off", {"message_id": 1}))
    finally:
        srv.stop()
    app2, srv2 = _app(tmp_path)
    try:
        assert app2.store.kv_get("voice_out") == "off"
        run(app2._command("/voice", {"message_id": 2}))
        assert _said(app2).startswith("Voice replies: off."), _said(app2)
    finally:
        srv2.stop()
