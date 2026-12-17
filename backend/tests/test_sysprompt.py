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

from solus import sysprompt as S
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

    # a window that cannot hold his box
    app._context_info = lambda: {"full_tokens": 6000, "used_tokens": 0,
                                 "source": "estimate"}
    big = app._front_messages("what did i say")[0]["content"]
    assert "Owner profile" not in big
    assert "Standing rules from the owner" in big
    assert any(e == "system_prompt_reduced" for e, _k in traced)

    # and the same box on a large window keeps it
    traced.clear()
    app._context_info = lambda: {"full_tokens": 32000, "used_tokens": 0,
                                 "source": "estimate"}
    kept = app._front_messages("what did i say")[0]["content"]
    assert "Owner profile" in kept
    assert len(kept) > len(big)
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
    for window in range(4000, 14001, 250):
        traced.clear()
        app._context_info = lambda w=window: {"full_tokens": w,
                                              "used_tokens": 0,
                                              "source": "estimate"}
        app._front_messages("what did i say")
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
    src = pathlib.Path(__file__).resolve().parents[1] / "solus" / "agent.py"
    text = src.read_text(encoding="utf-8")
    # ONE builder, one fit, and three lanes that call it: the guard used to
    # count three of each, which was the duplication itself.
    assert text.count("system = _sysp.Recorder()") == 1
    assert text.count("_sysp.assemble(system.parts, _win)") == 1
    assert text.count("self._system_parts(") == 3

