"""A job's clarifying question is a real answer and is delivered as written
(VISION rule_12, and decision 82).

The strip half is already pinned (`test_a_bare_question_is_not_a_reply.py`).
The DELIVERY half was held only by construction: `test_fixes.py` checks that
the ask marker is recorded on the path, not that he receives the question word
for word, unbounced, with nothing appended.

That is the half that can rot quietly. The delivery funnel bounces a line that
looks like an acknowledgement (`_is_ack_only`, `_is_generic_ack`), and a job
whose whole answer is "Which date do you want, the 14th or the 21st?" is one
pattern change away from being read as a bare ack and bounced back to the
worker - he then gets a silence or a "couldn't finish" instead of the one thing
the job needed from him.

Both tests drive `_deliver` the way a finished job does: no sleeps, no worker,
just the funnel and the transport.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import make_app, run  # noqa: E402

QUESTION = "Which date do you want, the 14th or the 21st?"
SHORT = "Which one: the pdf or the doc?"


def _deliver(tmp_path, text):
    app, srv = make_app(tmp_path, [])
    app.cfg.quiet_start = app.cfg.quiet_end = 0        # not his night
    tid = app.store.task_create("book the scan", "book me a scan next week")
    try:
        run(app._deliver({"task_id": tid, "ok": True, "files": [],
                          "text": text}))
    finally:
        srv.stop()
    said = [v for k, v in app.tg.sent if k == "text"]
    return app, tid, said


def test_a_job_that_ends_on_a_question_reaches_him_verbatim(tmp_path):
    app, tid, said = _deliver(tmp_path, QUESTION)
    assert len(said) == 1, (
        "a job's question was not the one thing sent: %r" % (said,))
    assert said[0].strip() == QUESTION, (
        "the question was rewritten on the way to him: %r" % (said[0],))
    for tail in ("(Part of this is unfinished.)", "Couldn't finish",
                 "couldn't finish"):
        assert tail not in said[0], (
            "a bounce note was appended to a real answer: %r" % (said[0],))
    assert not app.store.kv_get("empty_bounce:%d" % tid), (
        "the funnel counted the question as an empty delivery")


def test_a_one_word_question_is_not_bounced(tmp_path):
    app, tid, said = _deliver(tmp_path, SHORT)
    assert len(said) == 1, (
        "a short question was not delivered: %r" % (said,))
    assert said[0].strip() == SHORT, (
        "a short question was rewritten on the way to him: %r" % (said[0],))
    assert not app.store.kv_get("empty_bounce:%d" % tid), (
        "the funnel counted a short question as an empty delivery")


def test_a_worker_that_ends_on_a_question_reaches_the_funnel_with_it(tmp_path):
    """THE WIRING, NOT THE FUNNEL (review, 12-22).

    The two tests above drive `_deliver` themselves, so they prove what the
    funnel does with a question and nothing about whether a job's question ever
    gets there. This one runs a real worker whose last content is the question
    and asserts the funnel was handed that text.

    Red when the worker's text stops being carried into the result - broken in
    the worker, not in `_deliver`, because breaking `_deliver` would only
    re-test the funnel. The mutation is in the registry.
    """
    app, srv = make_app(tmp_path, {"worker": [{"content": QUESTION}],
                                   "front": []})
    seen = []
    orig = app._deliver

    async def spy(res):
        seen.append(dict(res or {}))
        return await orig(res)
    app._deliver = spy
    tid = app.store.task_create("book the scan", "book me a scan next week")
    try:
        run(app._worker_run(tid, "book the scan", "book me a scan next week"))
    finally:
        srv.stop()
    texts = [str(r.get("text") or "") for r in seen]
    assert seen, "the worker's result never reached the delivery funnel"
    assert any(QUESTION in t for t in texts), (
        "the funnel was handed %r, not the question the job ended on"
        % (texts,))
