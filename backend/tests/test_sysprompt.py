"""The system message is assembled to fit the model it is going to.

WHY (12-17): his box measures 30325 characters of system message - about 7.5k
tokens - before a single message or tool result, on free models whose windows
run 8k to 32k. Three budgets landed that night measuring fractions of that.
This pins the other half: the message is fitted to the window, blocks go in a
stated order, and a turn that runs reduced says so.

What is pinned, both directions: a window that holds everything drops nothing,
a small one drops in exactly the declared order and never the base or his
standing rules, and the profile leaving is recorded rather than silent.
"""

import tempfile
from datetime import datetime, timedelta, timezone

from stick import sysprompt as S
from test_core import make_app

LINE = ("he prefers an aisle seat on flights over three hours and tea in "
        "the morning, not coffee")


def _seg(name, text):
    return text


def _window_for(chars: int) -> int:
    """A window whose budget is about `chars`, with a little slack so the
    arithmetic of the reserve cannot decide the test."""
    return int(chars / S.CHARS_PER_TOKEN / (1 - S.RESERVE_FRAC)) + 200


def _blocks():
    """One segment per block, each with the head the builder writes."""
    return [
        "\nBase rules that are never dropped.\n",
        "\nWeekdays ahead: Dec 18 = Fri\n",
        "\nRuled out by him (never recommend these): Gemini\n",
        "\nNotes from today and yesterday:\n- something\n",
        "\nOwner profile (always current):\n" + "x" * 400 + "\n",
        "\nKept for good:\n- " + "y" * 200 + "\n",
        "\nRunning tasks right now: none.\n",
        "\nEarlier in this chat (a running summary):\n" + "z" * 400 + "\n",
        "\nStanding rules from the owner (his own words):\n- be terse\n",
        "\nMemory you hold right now:\n- " + "m" * 300 + "\n",
    ]


def test_every_segment_is_classified_and_the_base_is_not_a_block():
    names = [S.classify(s) for s in _blocks()]
    assert names == ["fixed", "weekdays", "ruled_out", "notes", "profile",
                     "pinned", "tasks", "summary", "rules", "memory"]
    assert S.classify("something else entirely") == "fixed"


def test_a_window_that_holds_everything_drops_nothing():
    segs = _blocks()
    text, dropped, reduced = S.assemble(segs, 32_000)
    assert dropped == [] and reduced is False
    assert text == "".join(segs)


def test_an_unknown_window_is_not_a_licence_to_drop_his_profile():
    segs = _blocks()
    for window in (0, None):
        text, dropped, reduced = S.assemble(segs, window)
        assert dropped == [] and reduced is False
        assert "Owner profile" in text


def test_a_small_window_drops_in_the_declared_order():
    segs = _blocks()
    # room for the base, the rules and the profile, and nothing else
    names = [S.classify(x) for x in segs]
    gone = ("weekdays", "notes", "memory", "ruled_out")
    room = sum(len(x) for x, n in zip(segs, names) if n not in gone)
    text, dropped, reduced = S.assemble(segs, _window_for(room))
    assert reduced is True
    assert dropped == ["weekdays", "notes", "memory", "ruled_out"], dropped
    # the three that matter stay, and the base is never touched
    assert "Standing rules" in text and "Owner profile" in text
    assert "Base rules" in text
    # and the order they left in is the declared one, not the written one
    order = [n for n in S.DROP_ORDER if n in dropped]
    assert order == dropped


def test_the_profile_going_is_named_so_a_turn_cannot_be_reduced_silently():
    segs = _blocks()
    names = [S.classify(x) for x in segs]
    gone = ("weekdays", "notes", "memory", "ruled_out", "profile")
    room = sum(len(x) for x, n in zip(segs, names) if n not in gone)
    text, dropped, reduced = S.assemble(segs, _window_for(room))
    assert "profile" in dropped           # named, so the caller can record it
    assert "Owner profile" not in text
    assert "Standing rules" in text       # his own words are never dropped


def test_the_recorder_keeps_the_order_the_builder_wrote():
    r = S.Recorder()
    r += "a"
    r += "b"
    assert str(r) == "ab" and len(r) == 2
    assert r.parts == ["a", "b"]


def test_a_real_front_turn_is_fitted_to_its_window(tmp_path):
    """The load path, not the function: a real _front_messages on a box with
    his profile and a small window comes back without the profile and with a
    trace line saying so."""
    app, srv = make_app(tempfile.mkdtemp(), [])
    app.cfg.timezone = "Asia/Calcutta"
    now = datetime(2026, 12, 17, 9, 5, tzinfo=timezone(timedelta(hours=5,
                                                                minutes=30)))
    app._local_now = lambda ts=None: now
    app.store.add_message("chat", "user", "hello")
    app.store.kv_set("core_memory", "he prefers aisle seats and tea " * 40)
    app.store.memory_dump = lambda limit=40, now=None: [
        f"{LINE} ({i})" for i in range(20)]
    app.store.recall_answer = lambda q: []
    app.store.pinned_facts = lambda limit=40: [f"{LINE} (kept {i})"
                                               for i in range(40)]
    app.store.instructions = lambda limit=20: [{"text": "be terse"}]
    traced = []
    real_trace = app.trace
    app.trace = lambda event, **kw: (traced.append((event, kw)),
                                     real_trace(event, **kw))[1]

    # THE WINDOW IS DERIVED, NOT TYPED (12-19). This pinned 12000 by hand,
    # chosen to sit just inside the floor when the front schema was smaller;
    # the schema then grew (people, watch, recipes, world, tool_search) and the
    # floor crossed the line, so the test started failing for a reason it does
    # not mention. Ask the module what the whole message needs, and set the
    # window one character below it: the drop path is exercised because the
    # message cannot fit whole, and the floor still fits because the droppable
    # blocks are several thousand characters.
    app._context_info = lambda: {"full_tokens": 400_000, "used_tokens": 0,
                                 "source": "estimate"}
    _whole = app._front_messages("what did i say")[0]["content"]
    _tools = app._tool_block_chars()
    # the smallest window that holds the whole message, then one step below
    # it: the room is now short of the whole by about 1000 characters, so the
    # droppable blocks have to give, and the floor sits thousands under that
    _whole_fits = S.min_window(len(_whole), _tools) or 0
    _need = max(_whole_fits - 250, 1_000)
    assert _whole_fits, "the front message cannot be fitted to any window"
    app._context_info = lambda: {"full_tokens": _need, "used_tokens": 0,
                                 "source": "estimate"}
    big = app._front_messages("what did i say")[0]["content"]
    # SOMETHING NAMED WAS DROPPED, AND THE RULES WERE NOT (12-19). Which block
    # goes first depends on how short the room is, so the test asserts the two
    # facts that hold at any window short of the whole: a named drop happened
    # and was recorded, and his standing rules survived it. Pinning "the
    # profile is gone" pinned one point on that scale, and the scale moved when
    # the schema grew.
    _reduced = [k for e, k in traced if e == "system_prompt_reduced"]
    assert _reduced, traced
    assert _reduced[0].get("dropped"), traced
    assert len(big) < len(_whole)
    assert "Standing rules from the owner" in big
    assert "You are Stick" in big

    # and the same box on a window that holds it whole keeps it
    traced.clear()
    app._context_info = lambda: {"full_tokens": _whole_fits + 5_000,
                                 "used_tokens": 0, "source": "estimate"}
    kept = app._front_messages("what did i say")[0]["content"]
    assert len(kept) > len(big)
    assert kept == _whole or len(kept) == len(_whole)
    assert not any(e == "system_prompt_reduced" for e, _k in traced)
    srv.stop()


def test_losing_the_profile_is_named_in_the_order_not_left_to_chance():
    """The profile goes before the summary, and that is deliberate: losing the
    conversation loses what was said, so the summary outlasts it. It means a
    small window can leave the agent without who he is while it still has what
    he said, which is exactly the kind of choice someone flips by accident, so
    the block that went is named rather than inferred."""
    segs = _blocks()
    names = [S.classify(x) for x in segs]
    gone = ("weekdays", "notes", "memory", "ruled_out", "profile")
    room = sum(len(x) for x, n in zip(segs, names) if n not in gone)
    text, dropped, _reduced = S.assemble(segs, _window_for(room))
    assert "profile" in dropped and "summary" not in dropped, dropped
    assert "Earlier in this chat" in text and "Owner profile" not in text


def test_a_real_turn_that_loses_the_profile_says_which_block_went(tmp_path):
    app, srv = make_app(tempfile.mkdtemp(), [])
    app.cfg.timezone = "Asia/Calcutta"
    now = datetime(2026, 12, 17, 9, 5, tzinfo=timezone(timedelta(hours=5,
                                                                minutes=30)))
    app._local_now = lambda ts=None: now
    app.store.add_message("chat", "user", "hello")
    app.store.kv_set("core_memory", "he prefers aisle seats and tea " * 40)
    app.store.chat_summary_set("He talked about the roof for a while. " * 20,
                               1)
    app.store.memory_dump = lambda limit=40, now=None: [f"{LINE} ({i})"
                                                        for i in range(20)]
    app.store.recall_answer = lambda q: []
    app.store.pinned_facts = lambda limit=40: []
    app.store.instructions = lambda limit=20: [{"text": "be terse"}]
    traced = []
    real = app.trace
    app.trace = lambda event, **kw: (traced.append((event, kw)),
                                     real(event, **kw))[1]
    # sweep the window until the trace names the profile; the box is fixed, so
    # the answer is deterministic, and a run that never names it fails here
    named = None
    # the top of the sweep follows the box: the front schema is part of what
    # is fitted, and at 18856 bytes (12-23, day_view) the window where the
    # profile goes and the summary stays sits just above 14000
    for window in range(4000, 16001, 250):
        traced.clear()
        app._context_info = lambda w=window: {"full_tokens": w,
                                              "used_tokens": 0,
                                              "source": "estimate"}
        try:
            app._front_messages("what did i say")
        except Exception:
            continue      # a window under the floor is refused, not fitted
        for event, kw in traced:
            if event == "system_prompt_reduced" and "profile" in \
                    str(kw.get("dropped", "")):
                named = (window, kw)
    assert named, "no window in the sweep dropped the profile and said so"
    window, kw = named
    assert "summary" not in str(kw.get("dropped", "")), kw
    assert int(kw.get("window") or 0) == window
    srv.stop()


def test_every_lane_that_builds_a_system_message_fits_it():
    """A structural guard, and it is only that: three lanes build a system
    message in agent.py (the front turn, a side chat, the quick lane) and each
    one has to hand its segments to the fit. It cannot prove a lane fits
    correctly - the tests above do that for the front - it proves a lane was
    not forgotten, which is how the second and third were missed the first
    time."""
    import pathlib
    src = pathlib.Path(__file__).resolve().parents[1] / "stick" / "agent.py"
    text = src.read_text(encoding="utf-8")
    # ONE builder, one fit, and three lanes that call it: the guard used to
    # count three of each, which was the duplication itself.
    assert text.count("system = _sysp.Recorder()") == 1
    assert text.count("_sysp.assemble(system.parts, _win,") == 1
    # NAME THE LANES, DO NOT COUNT CALL SITES (12-19). A count is a proxy for
    # "no lane forgot to fit its message", and a fourth call site appeared that
    # is not a lane at all - the boot-time window measurement, which builds the
    # message inside a try only to learn how long the floor is. The count said
    # 3, the tree had 4, and the failure named nothing.
    assert 'self._system_parts(t, lane="quick"' in text
    assert 'lane="side", sess=sess' in text
    assert 'lane="front",' in text
    # the fourth caller: the boot-time window check, which is a measurement
    assert 'self._system_parts("", lane="front", summ={})' in text



# ---- the whole request, not just the message -------------------------------

def test_the_budget_charges_the_tool_block_against_the_same_window():
    """A fitted message beside an uncounted schema block is a request that
    does not fit: the window holds the message, the schemas and the
    conversation, and the budget has to know all three."""
    plain = S.budget_chars(8000, 0)
    with_tools = S.budget_chars(8000, 13035)
    assert plain == 22400
    assert with_tools == plain - 13035
    # a block bigger than the usable window leaves nothing, not a negative
    assert S.budget_chars(8000, 40000) == 0
    # and an unknown window is still no fitting at all
    assert S.budget_chars(0, 13035) is None
    assert S.budget_chars(None, 13035) is None


def test_a_big_tool_block_makes_the_message_drop_more():
    segs = _blocks()
    # the smallest window that holds everything with no tool block, found by
    # sweeping rather than by arithmetic: the reserve has a floor, and the
    # floor is what decides the small end
    window = next(w for w in range(2000, 20000, 100)
                  if S.assemble(segs, w, 0)[1] == [])
    kept_plain, dropped_plain, _ = S.assemble(segs, window, 0)
    kept_tools, dropped_tools, _ = S.assemble(segs, window, 6000)
    assert dropped_plain == []
    assert dropped_tools, "the tool block was not charged"
    assert len(kept_tools) < len(kept_plain)
    # the order still holds, and the base and his rules are still there
    assert "Base rules" in kept_tools and "Standing rules" in kept_tools


def test_a_lane_header_is_never_dropped_on_its_own(tmp_path):
    """The quick lane's memory header is a sentence about how to read the
    block, not decoration: it says the recollections are not current state and
    the newer one wins. It is part of the memory block, so it can only leave
    with it - never on its own, which would be the same semantic loss the
    collapse nearly made."""
    app, srv = make_app(tempfile.mkdtemp(), [])
    app.cfg.timezone = "Asia/Calcutta"
    app.store.add_message("chat", "user", "hello")
    app.store.memory_dump = lambda limit=40, now=None: ["a fact"]
    app.store.recall_answer = lambda q: []
    seen = []
    real = S.assemble

    def watched(segments, window, tool_chars=0):
        seen.append(list(segments))
        return real(segments, window, tool_chars)

    S.assemble = watched
    try:
        app._system_parts("hello", lane="quick", note="")
    finally:
        S.assemble = real
    srv.stop()
    block = [x for x in seen[0] if "Memory you hold right now" in x]
    assert len(block) == 1
    assert "These are recollections, not current state" in block[0]
    assert "a fact" in block[0]
