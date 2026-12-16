"""A tool that could not do the thing must not be covered by the model's answer.

run_tool hands a failure back to the model as data, which it has to: the model
is what can retry or explain. But data is not a line. A model can answer "I
told Priya" after the send failed, and the next thing he learns is that Priya
never heard from him - the last silence in the tree, and the one with the worst
consequence (main 12-16).

The shape: the tool layer records the failure, and the reply funnel refuses to
let the turn end on it without a line. A reply that already admits the failure
is left exactly as it is, or every honest answer grows a second sentence.
"""

import asyncio

from test_core import make_app, run
from solus import tools as tools_mod


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def _trace(app, event):
    try:
        with open(app._log_path, "r", encoding="utf-8") as f:
            return [ln for ln in f if '"' + event + '"' in ln]
    except OSError:
        return []


def _turn(tmp_path, calls, answer):
    """A front turn with every toolset on.

    send_person lives in the people group, which a front turn does not offer by
    default (tools.front_default_toolsets excludes it), so the tool would be
    refused as disabled before it ever ran. The row is about a tool that ran
    and could not do the thing, so the test turns the group on."""
    script = {"front": [{"tool_calls": calls}, {"content": answer}],
              "memory": [], "supersede": []}
    app, srv = make_app(tmp_path, script)
    app.cfg.burst_debounce = 0.0
    return app, srv


def test_a_failed_send_is_said_even_when_the_model_says_it_worked(tmp_path):
    app, srv = _turn(tmp_path,
                     [("send_person", {"name": "Priya", "words": "on my way"})],
                     "Done, I told Priya you are on your way.")
    original = tools_mod._IMPLS["send_person"]
    original_sets = tools_mod.front_default_toolsets
    tools_mod.front_default_toolsets = lambda: set(tools_mod.TOOLSETS)

    def boom(args, ctx, app=None):
        raise RuntimeError("the channel is down")

    tools_mod._IMPLS["send_person"] = boom
    try:
        run(asyncio.wait_for(
            app._front_turn("tell priya I am on my way", None, 1), timeout=25))
    finally:
        tools_mod._IMPLS["send_person"] = original
        tools_mod.front_default_toolsets = original_sets
        srv.stop()
    texts = _texts(app)
    assert any("The message to Priya was not sent." in t for t in texts), texts


def test_a_send_that_refuses_is_said_too(tmp_path):
    """A refusal is not an exception, and it is the same silence: the tool
    declined to send and the model is free to answer as though it went."""
    app, srv = _turn(tmp_path,
                     [("send_person", {"name": "Priya", "words": "on my way"})],
                     "All set, Priya has it.")
    original = tools_mod._IMPLS["send_person"]
    original_sets = tools_mod.front_default_toolsets
    tools_mod.front_default_toolsets = lambda: set(tools_mod.TOOLSETS)

    def refuse(args, ctx, app=None):
        return "error: which one: Priya Sharma, Priya Nair? Nothing was sent."

    tools_mod._IMPLS["send_person"] = refuse
    try:
        run(asyncio.wait_for(
            app._front_turn("tell priya I am on my way", None, 1), timeout=25))
    finally:
        tools_mod._IMPLS["send_person"] = original
        tools_mod.front_default_toolsets = original_sets
        srv.stop()
    texts = _texts(app)
    assert any("The message to Priya was not sent." in t for t in texts), texts


def test_an_answer_that_already_admits_the_failure_is_left_alone(tmp_path):
    app, srv = _turn(tmp_path,
                     [("send_person", {"name": "Priya", "words": "on my way"})],
                     "I couldn't send that to Priya, the channel is down.")
    original = tools_mod._IMPLS["send_person"]
    original_sets = tools_mod.front_default_toolsets
    tools_mod.front_default_toolsets = lambda: set(tools_mod.TOOLSETS)

    def boom(args, ctx, app=None):
        raise RuntimeError("the channel is down")

    tools_mod._IMPLS["send_person"] = boom
    try:
        run(asyncio.wait_for(
            app._front_turn("tell priya I am on my way", None, 1), timeout=25))
    finally:
        tools_mod._IMPLS["send_person"] = original
        tools_mod.front_default_toolsets = original_sets
        srv.stop()
    texts = _texts(app)
    assert not any("was not sent" in t for t in texts), texts


def test_an_ordinary_tool_failure_does_not_earn_a_warning(tmp_path):
    """A search that found nothing is not a failure of the thing he asked
    for, and warning about it would teach him to ignore the warning."""
    app, srv = _turn(tmp_path, [("web_search", {"query": "priya"})],
                     "I looked and there is nothing to report.")
    original = tools_mod._IMPLS["web_search"]
    original_sets = tools_mod.front_default_toolsets
    tools_mod.front_default_toolsets = lambda: set(tools_mod.TOOLSETS)

    def boom(args, ctx, app=None):
        raise RuntimeError("search is down")

    tools_mod._IMPLS["web_search"] = boom
    try:
        run(asyncio.wait_for(app._front_turn("find priya", None, 1),
                             timeout=25))
    finally:
        tools_mod._IMPLS["web_search"] = original
        tools_mod.front_default_toolsets = original_sets
        srv.stop()
    texts = _texts(app)
    # exact: "no warning" and "a different warning" look the same to a
    # substring check, and the gate showed the difference by adding web_search
    # to MUST_SAY_TOOLS and watching this pass anyway (main 12-16)
    assert texts == ["I looked and there is nothing to report."], texts


def test_a_mixed_reply_does_not_silence_the_guard(tmp_path):
    """The gate's measurement, as a test: a reply that admits an unrelated
    failure and asserts this send worked is the mixed turn the guard exists
    for. A keyword search over the whole reply silenced it on exactly that."""
    app, srv = _turn(tmp_path,
                     [("send_person", {"name": "Priya", "words": "on my way"})],
                     "I couldn't reach your calendar, but Priya has the message.")
    original = tools_mod._IMPLS["send_person"]
    original_sets = tools_mod.front_default_toolsets
    tools_mod.front_default_toolsets = lambda: set(tools_mod.TOOLSETS)

    def boom(args, ctx, app=None):
        raise RuntimeError("the channel is down")

    tools_mod._IMPLS["send_person"] = boom
    try:
        run(asyncio.wait_for(
            app._front_turn("tell priya I am on my way", None, 1), timeout=25))
    finally:
        tools_mod._IMPLS["send_person"] = original
        tools_mod.front_default_toolsets = original_sets
        srv.stop()
    texts = _texts(app)
    assert any("The message to Priya was not sent." in t for t in texts), texts


def test_a_record_from_an_earlier_turn_is_said_not_appended(tmp_path):
    """The gate's two cases, in one test.

    A failure recorded while no front turn was running - a delegated send
    finishing after its turn, which is the worker send this row pins - must
    survive the next turn's start and be said. It must not be APPENDED to that
    turn's reply: the reply is about something else, and a true sentence in the
    wrong place is worse than the silence it replaces. And it must leave a
    trace, because a record dropped in silence is the defect this row exists to
    end (main 12-16)."""
    app, srv = make_app(tmp_path, {"front": [{"content": "Fine."}],
                                   "memory": [], "supersede": []})
    app.cfg.burst_debounce = 0.0

    async def go():
        # recorded between turns: no front turn is running here
        app._note_tool_failure("send_person", "the channel is down",
                               who="Priya")
        await app._front_turn("hello", None, 1)
        await asyncio.sleep(0.1)

    try:
        run(asyncio.wait_for(go(), timeout=25))
    finally:
        srv.stop()
    texts = _texts(app)
    assert "Fine." in texts, texts
    assert not any(t.startswith("Fine. The message") for t in texts), texts
    assert any("The message to Priya was not sent." in t for t in texts), texts
    # the numbers, not the name: was=0 (recorded outside any turn) and now>=1
    # (this turn's counter). Pinning the name alone would let a wrong key back
    # in the moment someone renames the event (main 12-16).
    import json
    stale = [json.loads(ln) for ln in _trace(app, "tool_failure_stale_said")]
    assert stale, "the record was not traced as stale"
    assert stale[-1]["was"] == 0, stale[-1]
    assert stale[-1]["now"] >= 1, stale[-1]


def test_a_workers_send_refusal_inside_a_turn_is_recorded_and_appended(tmp_path):
    """A worker may not send at all, and we chose for that to be said.

    The refusal comes back through the normal return ("sending to another
    person is his call and his tap"), so it is recorded as a send failure. The
    worker runs inside the turn that asked for it - TURN_SEQ is carried by the
    context into the tasks a turn spawns - so the record belongs to that turn
    and the reply appends the line rather than sending a second message. That is
    the behaviour, chosen deliberately: nothing went out, he may believe it did
    because the worker wrote the words, and a later row that decides otherwise
    has to change this test (main 12-16)."""
    from solus import outgoing
    from solus.store import TURN_SEQ

    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    ctx = tools_mod.ToolContext(app.cfg, app.store)
    ctx.is_worker = True
    ctx.enabled_toolsets = set(tools_mod.TOOLSETS)
    try:
        async def go():
            TURN_SEQ.set(7)         # the turn that asked the worker
            out = await tools_mod.run_tool(
                "send_person", {"name": "Priya", "words": "hi"}, ctx, app)
            said, _ = outgoing.apply("Here are the words for Priya.",
                                     outgoing.Ctx(app=app, reply_to=None,
                                                  kind="text"))
            return out, said

        out, said = run(asyncio.wait_for(go(), timeout=25))
    finally:
        srv.stop()
    assert "his call and his tap" in out, out
    assert "The message to Priya was not sent." in said, said


def test_a_failure_after_the_turn_spoke_still_gets_a_line(tmp_path):
    """The gate's case: a delegated send fails after the front has already
    answered. The reply cannot carry the line, so the turn-end path says it as
    its own message instead of dropping the record - dropping it is the silence
    this row exists to end (main 12-16)."""
    app, srv = make_app(tmp_path, {"front": [{"content": "On it."}],
                                   "memory": [], "supersede": []})
    app.cfg.burst_debounce = 0.0
    original = app._settle_memory

    async def settle_and_fail():
        await original()
        # the task finishing mid-turn, after the front turn's own text
        app._note_tool_failure("send_person", "the channel is down",
                               who="Priya")

    app._settle_memory = settle_and_fail

    async def go():
        await app._front_turn("tell priya I am on my way", None, 1)
        await asyncio.sleep(0.1)

    try:
        run(asyncio.wait_for(go(), timeout=25))
    finally:
        srv.stop()
    texts = _texts(app)
    assert "On it." in texts, texts
    assert any("The message to Priya was not sent." in t for t in texts), texts


def test_naming_the_person_is_not_admitting_the_send_failed(tmp_path):
    """The gate's narrow false negative: "I couldn't reach Priya on the phone."
    names her, matches an admission word, and says nothing about the message.
    An admission has to be about the send (main 12-16)."""
    app, srv = _turn(tmp_path,
                     [("send_person", {"name": "Priya", "words": "on my way"})],
                     "I couldn't reach Priya on the phone.")
    original = tools_mod._IMPLS["send_person"]
    original_sets = tools_mod.front_default_toolsets
    tools_mod.front_default_toolsets = lambda: set(tools_mod.TOOLSETS)

    def boom(args, ctx, app=None):
        raise RuntimeError("the channel is down")

    tools_mod._IMPLS["send_person"] = boom
    try:
        run(asyncio.wait_for(
            app._front_turn("tell priya I am on my way", None, 1), timeout=25))
    finally:
        tools_mod._IMPLS["send_person"] = original
        tools_mod.front_default_toolsets = original_sets
        srv.stop()
    texts = _texts(app)
    assert any("The message to Priya was not sent." in t for t in texts), texts


def test_a_claim_about_someone_else_still_leaves_this_failure_said(tmp_path):
    """The gate measured this and my note described it backwards: a reply that
    talks about the landlord does not address the failed send to Priya, so the
    line is said. Pinned so the description and the behaviour cannot drift
    apart again (main 12-16)."""
    app, srv = _turn(tmp_path,
                     [("send_person", {"name": "Priya", "words": "on my way"})],
                     "I couldn't reach your landlord, but I told your landlord.")
    original = tools_mod._IMPLS["send_person"]
    original_sets = tools_mod.front_default_toolsets
    tools_mod.front_default_toolsets = lambda: set(tools_mod.TOOLSETS)

    def boom(args, ctx, app=None):
        raise RuntimeError("the channel is down")

    tools_mod._IMPLS["send_person"] = boom
    try:
        run(asyncio.wait_for(
            app._front_turn("tell priya I am on my way", None, 1), timeout=25))
    finally:
        tools_mod._IMPLS["send_person"] = original
        tools_mod.front_default_toolsets = original_sets
        srv.stop()
    texts = _texts(app)
    assert any("The message to Priya was not sent." in t for t in texts), texts


def test_a_proactive_line_does_not_carry_a_failure_from_outside_a_turn(tmp_path):
    """The gate's measurement on the applied tree: TURN_SEQ's default is 0, so
    a failure recorded outside any front turn and a notice sent outside any
    front turn share the same bucket. Appended, a backup notice read "Backup
    finished, nothing to report. The message to Priya was not sent." - the
    append defect this row exists to stop, reachable with no exception at all
    (main 12-16)."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})

    async def go():
        app._note_tool_failure("send_person", "the channel is down",
                               who="Priya")
        await app._say("Backup finished, nothing to report.", proactive=True)
        await asyncio.sleep(0.1)

    try:
        run(asyncio.wait_for(go(), timeout=25))
    finally:
        srv.stop()
    texts = _texts(app)
    assert "Backup finished, nothing to report." in texts, texts
    assert not any(t.startswith("Backup finished") and "was not sent" in t
                   for t in texts), texts
    assert any("The message to Priya was not sent." in t for t in texts), texts
