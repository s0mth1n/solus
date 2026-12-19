"""The front's system message is exactly what it was before the collapse.

WHY A GOLDEN FILE (12-17). Three lanes built their own system message and had
drifted, so they were collapsed into one builder. The risk in that refactor is
not that it breaks loudly - it is that it changes one sentence's position or
drops a block and everything still passes, because no test asserts the front's
message as a whole. So the message is captured, normalised for the one value
that changes per call (the untrusted-block id), and compared byte for byte.

The golden was generated from the tree BEFORE the collapse and verified
identical on the tree after it. Regenerating it is a decision, not a
convenience: a diff here is a change in what the model is told, and the commit
that regenerates it has to say what changed and why.
"""

import json
import pathlib
import re
import tempfile
from datetime import datetime, timedelta, timezone

from test_core import make_app

GOLDEN = (pathlib.Path(__file__).resolve().parent / "fixtures"
          / "front_message_golden.json")


def _norm(text: str) -> str:
    # THE TURN'S ID MOVED INTO ITS OWN LINE (12-19). It used to appear only as
    # `id=...` inside the wrapper sentence; the cache work moved it to the
    # "Now, for this turn" block as "The turn's id is <hex>", which the old
    # pattern does not match, so the golden baked in one run's random id and
    # the test failed on every run after it. Both spellings are the same value
    # and both are normalised here.
    text = re.sub(r"id=[0-9a-f]{12}", "id=X", text)
    return re.sub(r"The turn's id is [0-9a-f]{12}", "The turn's id is X", text)


def _build(label: str) -> str:
    app, srv = make_app(tempfile.mkdtemp(), [])
    app.cfg.timezone = "Asia/Calcutta"
    now = datetime(2026, 12, 17, 9, 5, tzinfo=timezone(timedelta(hours=5,
                                                                minutes=30)))
    app._local_now = lambda ts=None: now
    app.store.add_message("chat", "user", "hello")
    if label == "his box":
        app.store.kv_set("core_memory",
                         "he prefers aisle seats and tea " * 40)
        app.store.memory_dump = lambda limit=40, now=None: [
            f"fact {i} about him" for i in range(20)]
        app.store.pinned_facts = lambda limit=40: [
            f"kept {i}" for i in range(3)]
        app.store.instructions = lambda limit=20: [{"text": "be terse"},
                                                   {"text": "never invent"}]
        app.store.daily_notes_recent = lambda: ["a note"]
        app.store.chat_summary_set("He talked about the roof. " * 20, 1)
    app._context_info = lambda: {"full_tokens": 32000, "used_tokens": 0,
                                 "source": "estimate"}
    text = app._front_messages("what did i say")[0]["content"]
    srv.stop()
    return _norm(text)


def test_the_front_message_is_byte_identical_to_the_capture():
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    for label in ("empty", "his box"):
        got = _build(label)
        want = golden[label]
        if got == want:
            continue
        i = next((k for k in range(min(len(got), len(want)))
                  if got[k] != want[k]), min(len(got), len(want)))
        raise AssertionError(
            f"the front message changed for {label!r} at character {i}:\n"
            f"  was: {want[max(0, i - 60):i + 90]!r}\n"
            f"  now: {got[max(0, i - 60):i + 90]!r}\n"
            "A diff here is a change in what the model is told. If it is "
            "intended, regenerate the golden in the same commit and say what "
            "changed.")
