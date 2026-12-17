"""One boot notice is one message: one send, one row, and words in it.

On his box at 12:36:13 UTC a self-check notice arrived twice in the same
second - once with its body and once reading only "A self-check failed at
boot." with nothing after it. The send happened once. The call site wrote a
second row of its own after the funnel had already recorded the exact words
that went out, and its copy was the header with the body cut off; the app's
history screen is rebuilt from those rows, so the notice appeared twice and
the second copy said a check had failed without saying which (main 12-16).

A notice with no body is never sent either: the header is only ever the
first line of something.
"""

import asyncio
import os

from solus import doctor as _doctor
from test_core import make_app, run

HEADER = "A self-check failed at boot."


def _trace(app, event):
    try:
        with open(app._log_path, "r", encoding="utf-8") as f:
            return [ln for ln in f if '"' + event + '"' in ln]
    except OSError:
        return []


def _report(message="the shell sandbox did not answer its probe.",
            fix="Run: solus doctor --fix"):
    return {"checks": [{"id": "sandbox", "level": "fail",
                        "message": message, "fix": fix},
                       {"id": "data_modes", "level": "ok",
                        "message": "", "fix": ""}],
            "summary": {"fail": 1, "warn": 0, "skip": 0}}


def _drive(tmp_path, rep=None, twice=False, stop_raises=False):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    monkey_report = rep or _report()
    # A BARE ASSIGNMENT LEAKS (main 12-17): this used to be
    # `_doctor.doctor = lambda a: monkey_report` with no restore, so every
    # later file in the same process called the stub instead of the real
    # doctor. test_confinement_report's sandbox row then read the stub's
    # message and failed in a batch while passing alone. Put it back.
    _real_doctor = _doctor.doctor
    _doctor.doctor = lambda a: monkey_report

    async def go():
        await app._doctor_boot()
        if twice:
            await app._doctor_boot()
        await asyncio.sleep(0.05)

    if stop_raises:
        def _boom():
            raise RuntimeError("stop failed")
        srv.stop = _boom
    try:
        run(go())
    finally:
        # the restore comes FIRST: a cleanup that raises must not be able to
        # skip it (gate, 12-17 - a srv whose stop() raises left the stub in
        # place, which is the same leak one step further in)
        _doctor.doctor = _real_doctor
        srv.stop()
    rows = [r[1] for r in app.store.db.execute(
        "SELECT role, content FROM messages WHERE session='chat'"
        " AND role='assistant' ORDER BY id").fetchall()]
    return app, [v for k, v in app.tg.sent], rows


def test_one_boot_notice_is_one_send_and_one_row(tmp_path):
    app, sent, rows = _drive(tmp_path)
    assert len(sent) == 1, sent
    assert "the shell sandbox did not answer" in sent[0]
    assert len(rows) == 1, rows
    assert rows[0] == sent[0], (rows[0], sent[0])
    assert HEADER not in rows, "the header-only copy is back in the chat"


def test_the_same_failure_set_does_not_notice_twice(tmp_path):
    # the fix is one writer, not dedupe harder: a second boot with the same
    # failures says nothing at all
    app, sent, rows = _drive(tmp_path, twice=True)
    assert len(sent) == 1, sent
    assert len(rows) == 1, rows


def test_a_failure_with_no_words_is_not_announced(tmp_path):
    # a message that says something is wrong and refuses to say what is
    # worse than the warning it was carrying
    app, sent, rows = _drive(tmp_path, _report(message="", fix=""))
    assert sent == [], sent
    assert rows == [], rows
    assert _trace(app, "doctor_notice_empty"), "the refusal was not recorded"


def test_an_empty_reply_is_never_sent(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        async def go():
            await app._say("")
            await app._say("   \n  ")
            await app._say("", buttons=[("OK", "ok:1")])   # a card is not empty
            await asyncio.sleep(0.05)

        run(go())
        sent = [v for k, v in app.tg.sent]
        assert len(sent) == 1, sent
        assert _trace(app, "empty_send_refused"), "the refusal was not recorded"
    finally:
        srv.stop()


def test_the_restore_happens_even_when_the_cleanup_raises(tmp_path):
    """The gate's residual: a restore that sits after something that can raise
    is not a restore. The stub must be gone even when srv.stop() blows up."""
    import pytest as _pytest
    real = _doctor.doctor
    with _pytest.raises(RuntimeError):
        _drive(tmp_path, stop_raises=True)
    assert _doctor.doctor is real, _doctor.doctor
