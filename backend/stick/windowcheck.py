"""The smallest window the front turn can be sent on, said once at boot.

A box whose configured window cannot hold the typed rules plus the tool
schemas refuses every single turn, one message at a time: "I can't answer on
this: what I have to send needs about N tokens and X has M". The numbers are
known at startup - the rules and the schemas are the same on every turn, and
the window is in the config - so the box says it once, with what to change,
instead of spending every turn discovering it again (main 12-18).

The tools-only case is the one a number cannot fix: when the schemas alone
are over every configured window, raising the context below that changes
nothing, and the line says so rather than sending the owner round the same
loop with a bigger number.
"""


def line(needs: int, entry: str = "", have: int = 0,
         tools_floor: int = 0) -> str:
    """One line naming the floor, the window, and what would change it.

    `needs` is the smallest window that can hold the rules and the schemas,
    `have` what the named provider offers, and `tools_floor` the smallest
    window that can hold the schemas even with no rules at all. Empty string
    when there is nothing to say (no floor measured, or the window fits)."""
    try:
        needs = int(needs or 0)
        have = int(have or 0)
        tools_floor = int(tools_floor or 0)
    except (TypeError, ValueError):
        return ""
    if needs <= 0:
        return ""
    if have and have >= needs:
        return ""
    entry = str(entry or "").strip()
    if tools_floor and tools_floor >= needs:
        # no window below the schemas' own floor can send a turn, so naming a
        # context setting to raise would be advice that cannot work
        return (f"This box cannot answer any turn: the tool schemas alone need "
                f"a window of about {tools_floor} tokens, and the largest one "
                f"configured is {have or 'none'}"
                + (f" ({entry})" if entry else "")
                + ". No context setting below that can send a message: use a "
                "model with a window that size, or offer fewer tools.")
    if entry and have:
        return (f"This box cannot answer any turn: the rules and the tool "
                f"schemas need about {needs} tokens and {entry} has {have}, so "
                f"every message is refused. Raise {entry} to a window of at "
                f"least {needs} tokens, or use a model with a window that "
                f"size.")
    return (f"This box cannot answer any turn: the rules and the tool schemas "
            f"need a window of about {needs} tokens"
            + (f" and the largest configured is {have}" if have else "")
            + ". Use a model with a window at least that size.")
