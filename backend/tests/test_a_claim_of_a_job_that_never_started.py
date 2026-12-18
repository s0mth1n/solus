"""A claim that a background job started, with no call behind it (live 12-18).

app_history 515: "Background job started: id 1, title sleep 300" reached him
from a turn that logged llm_turn tool_calls 0. The box lane only got the truth
by re-asking with the tool names in the message.

Why the backstop missed it, and it was not the artefact: the predicates are
family-based. _light_claim (the retry test) knew links, files, messages, saves,
reminders and schedules, and _claim_class (the delivery correction) knew the
first four. Neither had a family for starting a background job, so the id and
the title in the sentence made it convincing to a reader and invisible to the
guard - the specifics had nothing to do with it.

Both families are here now, and the backing act is the tool that actually
starts one: start_command.
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from solus import agent as A  # noqa: E402
from test_core import make_app, run  # noqa: E402

INCIDENT = "Background job started: id 1, title sleep 300"


def test_the_live_sentence_is_a_claim_now():
    assert A._light_claim(INCIDENT), "the retry test does not see it"
    assert A._claim_class(INCIDENT) == "job", A._claim_class(INCIDENT)


def test_the_other_shapes_of_the_same_claim():
    for s in ("Started the job in the background.",
              "The background task is running.",
              "Job 3 is running now.",
              "Started task id 12."):
        assert A._claim_class(s) == "job", s


def test_ordinary_prose_is_not_a_claim():
    """A question, and a command that was run in the turn: neither asserts a
    job's state.

    A DECISION, NOT A TEST BENT TO FIT (main 12-19). This used to hold "The
    sleep 300 job finished at 3" as ordinary prose, because the old family
    only knew the words that say one was STARTED. That narrower rule is
    exactly what let the live sentence through - "The job is already running
    (task 41)" names a job's state with none of the starting words - so the
    class is now "a job noun or id in a clause that is not a question and not
    a denial", and a finished job is a claim about a job like any other. It is
    not refused for being a claim: it is judged by the box's registry, and
    kept when the job is there (see the next test).
    """
    for s in ("Do you want me to start a background job?",
              "I ran sleep 300 for five minutes."):
        assert A._claim_class(s) != "job", s
        assert not A._light_claim(s), s
    # the class, and what settles it
    assert A._claim_class("The sleep 300 job finished at 3.") == "job"
    assert A._asserts_job_state("The sleep 300 job finished at 3.")


def test_the_claim_is_backed_by_start_command_and_nothing_else():
    assert A._claim_backed("job", {"start_command"}, False)
    assert not A._claim_backed("job", {"shell", "web_search"}, False)
    assert "No background job was started" in A._claim_truth("job")


def test_a_turn_with_no_call_saying_it_started_a_job_is_retried_and_corrected(
        tmp_path):
    """The live shape end to end: the model answers with the sentence and
    calls nothing. The backstop gives the turn one more pass; the answer that
    survives it cannot reach him claiming a job started."""
    steps = [{"content": INCIDENT}, {"content": INCIDENT}]
    queue = list(steps)

    def step(body):
        return queue.pop(0) if queue else {"content": "ok"}
    app, srv = make_app(tmp_path, {"front": [step],
                                   "worker": [lambda b: {"content": "ok"}]})
    events = []
    orig = app.trace
    app.trace = lambda e, **f: (events.append((e, f)), orig(e, **f))

    async def go():
        await app.handle({"text": "run sleep 300 in the background",
                          "message_id": 3})
        for _ in range(60):
            await asyncio.sleep(0.02)
    run(go())
    srv.stop()
    retried = [f for e, f in events if e in ("claim_without_call_retry",
                                             "light_turn_claim_retry")]
    assert retried, [e for e, _f in events][-12:]
    said = [b for k, b in app.tg.sent if k == "text"]
    assert said, "nothing was said at all"
    assert not any("Background job started" in t for t in said), said
    assert any("No background job was started" in t for t in said), said
