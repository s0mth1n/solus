"""The / menu is the catalog, cut to what Telegram accepts (12-16).

The menu Telegram shows when he types "/" was a hand-kept ten: /new, /stop,
/tasks, /wyd, /watches, /model, /schedules, /rules, /memory and /help. The
other 22 catalog commands were reachable and absent from the menu.

It is now built from COMMANDS. Telegram takes 1-32 characters of lowercase
letters, digits and underscores and fails the whole setMyCommands call on one
bad entry, so /memory-log, /memory-restore and /prune-report stay out of the
menu and are still reachable by typing them.
"""
import asyncio
import re

from solus import telegram
from solus.agent import Solus


def run(c):
    return asyncio.run(c)


def _legal(name):
    return bool(re.fullmatch(r"[a-z0-9_]{1,32}", name.lstrip("/")))


def _menu(tg):
    """What setup() would send, captured from the bot itself."""
    sent = {}

    async def _post(method, **kwargs):
        if method == "setMyCommands":
            sent.update(kwargs["json"])
            return True
        return {"username": "solus_bot"}

    tg._post = _post
    run(tg.setup())
    return {c["command"]: c["description"] for c in sent["commands"]}


def test_setup_sends_every_catalog_command_telegram_accepts():
    menu = _menu(telegram.Telegram("123:abc", [7]))
    for name, _usage, summary, _mobile in Solus.COMMANDS:
        if _legal(name):
            assert menu.get(name.lstrip("/")) == summary, name
    assert len(menu) == len([n for n, *_ in Solus.COMMANDS if _legal(n)])


def test_a_hyphenated_command_stays_out_of_the_menu_and_stays_reachable():
    menu = _menu(telegram.Telegram("123:abc", [7]))
    catalog = [n.lstrip("/") for n, *_ in Solus.COMMANDS]
    assert "memory-log" in catalog and "memory-log" not in menu
    assert "memory-restore" in catalog and "memory-restore" not in menu
    assert "prune-report" in catalog and "prune-report" not in menu


def test_every_menu_entry_is_legal_for_telegram():
    for c in telegram.bot_commands(Solus.COMMANDS):
        assert re.fullmatch(r"[a-z0-9_]{1,32}", c["command"]), c
        assert 1 <= len(c["description"]) <= 256, c


def test_a_new_catalog_command_reaches_the_menu():
    menu = telegram.bot_commands(Solus.COMMANDS + (
        ("/frobnicate", "/frobnicate [level]", "Test command", False),))
    assert {"command": "frobnicate", "description": "Test command"} in menu
