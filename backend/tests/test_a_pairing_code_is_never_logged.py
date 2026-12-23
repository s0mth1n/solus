"""A pairing code never leaves the message it was typed in (no-commands E).

The pairing module's own docstring promises codes are never logged, and the
front door traces the first 60 characters of every message, hands the text to
the model and stores the row. So a code typed in chat was in all three. The
scrub exists; before this file nothing ran it, and the reviewer's condition on
part E was a test that runs pairing and then greps the trace and the log for
the code.

The rule the scrub applies is a whole token of exactly CODE_LEN characters
from ALPHABET, so ordinary words and ids survive it - which is what the second
case here checks, because a scrub that eats ordinary text is a different
defect.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from test_core import make_app, run  # noqa: E402

from stick.pairing import ALPHABET, CODE_LEN, Pairing, scrub_codes  # noqa: E402

# a whole token of exactly CODE_LEN characters from the alphabet
CODE = ALPHABET[:CODE_LEN]


def _drive(tmp_path, text):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}] * 4,
                                   "worker": []})
    # the scrub runs only where a pairing store is live, which is the same
    # condition the front door uses
    app.tg.pairing = Pairing(str(tmp_path / "telegram_pairing.json"))

    async def go():
        await app.handle({"text": text, "message_id": 1, "chat_id": 555})
        for _ in range(20):
            await asyncio.sleep(0.02)
    try:
        run(go())
    finally:
        srv.stop()
    return app


def test_a_code_typed_in_chat_is_not_in_the_trace_or_the_log(tmp_path):
    app = _drive(tmp_path, f"my pairing code is {CODE}")
    log = open(app._log_path).read() if os.path.exists(app._log_path) else ""
    assert CODE not in log, "the code reached the trace log"
    assert "[pairing code]" in log, (
        "nothing was scrubbed, so this test cannot tell a miss from a "
        "different path: " + log[-400:])
    rows = [r["content"] for r in app.store.db.execute(
        "SELECT content FROM messages").fetchall()]
    assert all(CODE not in (c or "") for c in rows), (
        "the code reached a stored message")


def test_the_scrub_leaves_ordinary_words_and_ids_alone():
    """The control. A scrub that eats ordinary text is its own defect."""
    assert scrub_codes("call me at 8") == "call me at 8"
    assert scrub_codes("task 12345 done") == "task 12345 done"
    assert scrub_codes(f"code {CODE} please") == "code [pairing code] please"
    # a longer run is not a code: the rule is a whole token of exactly that
    # many characters
    assert scrub_codes(CODE + "Z") == CODE + "Z"
