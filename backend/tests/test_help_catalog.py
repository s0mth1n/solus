"""/help says what it can do, in plain words, and names no command (F, 12-21).

This file used to assert the opposite: that /help was the catalog - every
command's usage string joined in order, and a command added to COMMANDS
reaching /help in the same edit. That catalog no longer exists. F took the
dispatch off chat and left two commands, /start and /help, both Telegram-only
(the owner's rule in stick-workflow#40); a help that listed them would be a
menu of two commands, one of which is itself, which is the one thing help must
not be.

So the pair that asserted the catalog retires with it, and what is pinned here
is the invariant that survives: /help names no slash word, and it still tells
him the families of thing he can ask for - the point of help in the first
place. The chat door (/help typed in a message) is pinned in
tests/test_no_commands.py::test_help_names_no_command; this file drives the
handler's own answer.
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


def _help(tmp_path):
    app, said = _app(tmp_path)
    assert run(app._command("/help", {"message_id": 1})) is True
    assert said and said[-1].strip(), "no reply to /help"
    return said[-1]


def test_help_names_no_slash_word(tmp_path):
    """The rule the whole plan turns on: nothing he reads is a command.

    A help that answers with "/start, /help" is a menu of the two commands
    the spec kept for Telegram's own use, and the second entry is the one he
    just typed.
    """
    body = _help(tmp_path)
    assert "/" not in body, body


def test_help_describes_the_families_it_can_do(tmp_path):
    """Naming no command is not the same as saying nothing useful.

    Each entry is a family of thing Stick actually does, with the words the
    sentence uses for it. A family dropped from the sentence fails here even
    though "names no command" still passes - that is the gap this file exists
    to close, and it is why the old catalog pair could not simply be deleted.
    """
    body = _help(tmp_path).lower()
    families = {
        "looking something up": ("look",),
        "booking or buying": ("book", "buy"),
        "writing and sending": ("write", "send"),
        "reminders and watches": ("remind", "watch"),
        "mail, files and calendar": ("mail", "file", "calendar"),
        "code and tests": ("code", "test"),
        "what it remembers": ("remember",),
        "plain words are enough": ("plain words",),
    }
    missing = [name for name, words in families.items()
               if not any(w in body for w in words)]
    assert not missing, f"/help does not mention: {missing}\n{body}"
