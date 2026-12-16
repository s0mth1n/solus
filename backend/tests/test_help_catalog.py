"""/help is the catalog: every command, with the catalog's own usage (12-16).

The help line was kept by hand and listed 19 of the catalog's commands.
/history, /runs, /unschedule, /memory-log, /memory-restore, /deliveries,
/voice, /brief, /pair, /update, /usage and /help itself were in COMMANDS,
reachable from chat, and missing from the one place an owner looks them up.
It also carried its own copy of every usage string, so /archives said
"[page]" while the catalog said "[page|restore <id>|search <words>]".

The line now joins the catalog's usage strings, so a command added to
COMMANDS reaches /help in the same edit.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from tests.test_core import make_app, run


def _app(tmp_path):
    app, _srv = make_app(tmp_path, [])
    said = []

    async def _say(text, *a, **k):
        said.append(text)

    app._say = _say
    return app, said


def test_help_is_the_catalog_usages_in_order(tmp_path):
    app, said = _app(tmp_path)
    assert run(app._command("/help", {"message_id": 1})) is True
    assert said[-1] == " ".join(
        c["usage"] for c in app._commands()["commands"])


def test_every_catalog_command_is_named_in_help(tmp_path):
    app, said = _app(tmp_path)
    assert run(app._command("/help", {"message_id": 1})) is True
    tokens = said[-1].split()
    for c in app._commands()["commands"]:
        assert c["name"] in tokens, c["name"]


def test_a_new_catalog_command_reaches_help_without_another_edit(
        tmp_path, monkeypatch):
    app, said = _app(tmp_path)
    catalog = type(app).COMMANDS + (
        ("/frobnicate", "/frobnicate [level]", "Test command", False),)
    monkeypatch.setattr(type(app), "COMMANDS", catalog)
    assert run(app._command("/help", {"message_id": 1})) is True
    assert "/frobnicate [level]" in said[-1]
