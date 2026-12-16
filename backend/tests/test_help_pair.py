"""The /pair entry marks the code as optional (12-16).

`/pair` on its own is the way to hear who is waiting: the handler asks the
control for the pending list and answers with the count, and only looks at a
code when one is given. The catalog wrote the code as required, so the entry
hid the form the command offers first.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from tests.test_core import make_app, run


def _app(tmp_path):
    app, srv = make_app(tmp_path, [])
    said = []

    async def _say(text, *a, **k):
        said.append(text)

    app._say = _say
    calls = []

    def _control(key):
        calls.append(key)
        if key.startswith("telegram_approve:"):
            return {"ok": True}
        return {"pending": []}

    app._telegram_control = _control
    return app, said, calls, srv


def _entry(app, name):
    return next(c for c in app._commands()["commands"] if c["name"] == name)


def test_the_bare_form_answers_and_the_entry_marks_the_code_optional(tmp_path):
    app, said, calls, srv = _app(tmp_path)
    try:
        assert run(app._command("/pair", {"message_id": 1})) is True
        assert calls == ["telegram"]                  # no code: the status form
        assert said[-1] == "Nobody is waiting."
        assert run(app._command("/pair 123456", {"message_id": 2})) is True
        assert calls[-1] == "telegram_approve:123456"
        assert said[-1] == "Approved. They can message the bot now."
        usage = _entry(app, "/pair")["usage"]
        assert "[code]" in usage, usage
    finally:
        srv.stop()
