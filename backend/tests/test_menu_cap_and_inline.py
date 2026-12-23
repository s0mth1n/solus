"""The menu is capped and ordered; the inline picker is not capped (12-17).

Find 35 of the comparison, read at hermes-agent f19ebcf,
apps/docs/content/en/user-guide/messaging/telegram.md, "Command menu priority
and cap" and "Inline command picker: search every command (no cap)". Their
point is that the `/` menu stops at 60 so the payload does not fail, that the
trim is ordered by a priority list rather than left arbitrary, and that the
command he cannot find in the menu is still reachable through inline mode,
served only to the allowlist.

Stick' catalog is 45 today, so the cap trims nothing yet. These tests build a
catalog bigger than the cap so the rule is exercised before it is needed.
"""
import asyncio

from stick import telegram
from stick.agent import Stick


def _catalog(n):
    return tuple((f"/cmd{i}", f"/cmd{i}", f"Command number {i}", False)
                 for i in range(n))


def test_the_menu_stops_at_sixty_and_a_priority_command_keeps_its_slot():
    catalog = _catalog(80)
    menu = telegram.bot_commands(catalog, priority=["cmd79"])
    assert len(menu) == telegram.MENU_MAX == 60
    assert menu[0]["command"] == "cmd79", menu[:3]
    assert "cmd0" in [c["command"] for c in menu]


def test_the_cap_is_clamped_to_what_the_api_takes():
    catalog = _catalog(120)
    assert len(telegram.bot_commands(catalog, max_commands=500)) == 100
    assert len(telegram.bot_commands(catalog, max_commands=0)) == 1


def test_the_inline_picker_finds_the_command_the_menu_trimmed():
    catalog = _catalog(80)
    menu = {c["command"] for c in telegram.bot_commands(catalog)}
    assert "cmd79" not in menu            # trimmed from the menu
    results, nxt = telegram.inline_results(catalog, "cmd79")
    assert [r["id"] for r in results] == ["cmd79"], results
    assert nxt == ""


def test_the_first_word_filters_and_the_rest_is_carried():
    """Their rule: the word filters by name or summary, the rest is the
    argument. A summary match is a hit too, so /pause comes back for "new"
    because its summary says "Pause new automatic work".

    Built on a catalog of its own rather than Stick.COMMANDS: F of the
    no-commands plan left that one name (/start), and this is a rule about
    the picker, not about what Stick offers."""
    catalog = (("/new", "/new", "Mark a new topic in this chat", False),
               ("/pause", "/pause", "Pause new automatic work", True))
    results, _ = telegram.inline_results(catalog, "new hello world")
    ids = [r["id"] for r in results]
    assert "new" in ids and "pause" in ids, ids
    got = [r for r in results if r["id"] == "new"][0]
    assert got["input_message_content"]["message_text"] == "/new hello world"


def test_the_answer_is_paged():
    catalog = _catalog(80)
    page, nxt = telegram.inline_results(catalog, "")
    assert len(page) == telegram.INLINE_PAGE and nxt == "50", (len(page), nxt)


def _poll(tg, updates):
    async def _post(method, **kw):
        if method == "getUpdates":
            return updates
        tg.calls.append((method, kw.get("json") or {}))
        return True

    tg.calls = []
    tg._post = _post
    return asyncio.run(tg.poll())


def test_a_stranger_gets_an_empty_list_not_the_catalog():
    """The edge: an inline query arrives from a chat the bot is not in."""
    tg = telegram.Telegram("123:abc", [424242])
    out = _poll(tg, [{"update_id": 1, "inline_query": {
        "id": "iq1", "from": {"id": 999}, "query": "start", "offset": ""}}])
    answers = [j for m, j in tg.calls if m == "answerInlineQuery"]
    assert answers and answers[0]["results"] == [], tg.calls
    assert out == [], out


def test_the_owners_inline_query_is_answered_and_sends_no_message():
    tg = telegram.Telegram("123:abc", [424242])
    out = _poll(tg, [{"update_id": 1, "inline_query": {
        "id": "iq2", "from": {"id": 424242}, "query": "start", "offset": ""}}])
    answers = [j for m, j in tg.calls if m == "answerInlineQuery"]
    assert answers and answers[0]["results"], tg.calls
    assert answers[0]["inline_query_id"] == "iq2"
    assert out == [], out
