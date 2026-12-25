"""The "/" menu is empty, and the builder still knows Telegram's limits.

The menu Telegram shows when he types "/" was built from COMMANDS, cut to
what the Bot API takes. F of the no-commands plan (12-21) emptied it:
VISION.md says Stick has no commands, and the menu was the last surface
offering him some. setup() now registers an empty list, which is what
tests/test_no_commands.py::test_the_command_menu_is_empty pins.

bot_commands stays as the one place the API's own limits are written down -
1-32 characters of lowercase letters, digits and underscores, and one bad
entry fails the whole setMyCommands call - so the day a menu comes back it
comes back through here rather than as a second implementation.
"""
import asyncio
import re

from stick import telegram
from stick.agent import Stick


def run(c):
    return asyncio.run(c)


def _legal(name):
    return bool(re.fullmatch(r"[a-z0-9_]{1,32}", name.lstrip("/")))


def _catalog(n):
    return tuple((f"/cmd{i}", f"/cmd{i}", f"Command number {i}", False)
                 for i in range(n))


def _menu(tg):
    """What setup() would send, captured from the bot itself."""
    sent = {}

    async def _post(method, **kwargs):
        if method == "setMyCommands":
            sent.update(kwargs["json"])
            return True
        return {"username": "stick_bot"}

    tg._post = _post
    run(tg.setup())
    return sent


def test_setup_registers_start_and_help_only():
    """F (12-21): two commands, Telegram only - the owner's rule."""
    sent = _menu(telegram.Telegram("123:abc", [7]))
    assert sent == {"commands": [
        {"command": "start", "description": "Start here"},
        {"command": "help",
         "description": "What I can do, in plain words"}]}, sent


def test_the_builder_still_drops_what_telegram_would_refuse():
    """The rule the menu needed has not moved: a name Telegram cannot parse
    is left out rather than failing the whole call."""
    catalog = (("/memory-log", "/memory-log", "Memory history", False),
               ("/start", "/start", "Start here", True))
    menu = [c["command"] for c in telegram.bot_commands(catalog)]
    assert menu == ["start"], menu


def test_every_menu_entry_is_legal_for_telegram():
    for c in telegram.bot_commands(_catalog(80)):
        assert re.fullmatch(r"[a-z0-9_]{1,32}", c["command"]), c
    assert all(_legal(n) for n, *_ in Stick.COMMANDS)
