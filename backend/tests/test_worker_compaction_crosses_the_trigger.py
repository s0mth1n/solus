"""The worker path really compacts, and the measurement says by how much.

Measured (12-17) while answering "does compaction ever grow what it compacts":
the front's /compress was easy to drive, the worker's mid-loop call was not.
Two scripted runs ended after eight model calls with the token count rising
monotonically and the same numbers at two different window settings, which read
as "the worker cannot reach the trigger" and was not that at all: the test app
declares no context window on its provider, so _context_window() is 0 and no
compaction can fire, and the scripted tool results were far too small to fill a
window in eight steps.

What makes it reachable is what test_compact.py's own worker test already knew:
a real window on the provider, and tool results that are actually big (files in
the worker's own scratch). This test drives that run and asserts the event, the
summariser call, and that the transcript after the compaction is smaller than
before it - the question the row was about.
"""
import asyncio
import json

from test_core import make_app
from stick import compact as C

WINDOW = 12000
SUMMARY = ("## Goal\nread the notes and write the pdf\n## Done\nread notes\n"
           "## Facts\n47500\n## Pending\nwrite it\n## Unverified\nNone")


def test_the_worker_crosses_the_trigger_and_summarises(tmp_path):
    script = {"worker": [{"tool_calls": [("read_file", {"path": f"big{i}.txt"})]}
                         for i in range(14)] + [{"content": "STATUS: DONE\nall done"}],
              "front": []}
    app, srv = make_app(tmp_path, script)
    for p in app.cfg.providers:
        p.context = WINDOW
    # and it is really there: a window of 0 means nothing compacts and this
    # test would pass while measuring nothing
    assert app._context_window() == WINDOW
    asked = []

    async def fake(prompt):
        asked.append(prompt)
        return SUMMARY
    app._summarize_light = fake
    tid = app.store.task_create("t", "read the pages and write the pdf")
    scratch = tmp_path / "out" / f"w{tid}"
    scratch.mkdir(parents=True, exist_ok=True)
    for i in range(14):
        (scratch / f"big{i}.txt").write_text("z" * 5000)

    sizes = []
    orig = app.llm.chat

    async def chat(msgs, **kw):
        sizes.append(C.est_tokens(msgs))
        return await orig(msgs, **kw)
    app.llm.chat = chat

    try:
        asyncio.run(asyncio.wait_for(
            app._worker_run(tid, "t", "read the pages and write the pdf"), 60))
    finally:
        srv.stop()

    with open(app._log_path, encoding="utf-8") as fh:
        log = fh.read()
    events = [json.loads(ln) for ln in log.splitlines()
              if '"worker_compacted"' in ln]
    assert events, "the worker never compacted: the window was never crossed"
    assert events[0]["summarised"] is True, (
        "the compaction ran and summarised nothing: " + json.dumps(events[0]))
    assert asked, "the summariser was never called"
    assert len(asked) == 1, f"one compaction, one summary call: {len(asked)}"
    # and the thing the row was about: the transcript after is smaller
    after = sizes[sizes.index(max(sizes)) + 1]
    assert after < max(sizes), (
        f"the call after the compaction was not smaller: {sizes}")
    assert after < WINDOW, sizes
