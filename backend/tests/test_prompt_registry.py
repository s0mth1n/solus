"""The front prompt describes the build it is running in (12-16).

The tool, group and switch sentences are generated from the live registry
(stick/tools.py) and the Config; the typed rules are behaviour only. These
tests are the guard: they fail when the typed text names a tool this build
does not have, when a tool exists that the config switches off, and when
the capability block stops matching the schema the model is actually given.
"""
import os
import re

# THE KEY THIS FILE NAMES (12-17): the provider below reads K1, so the test
# passed or failed by whatever the machine had set.
os.environ.setdefault("K1", "test-key")

from stick import prompts, tools
from stick.config import Config, Provider


def _cfg(**kw):
    p = Provider(name="p1", base_url="https://example.invalid/v1",
                 api_key_env="K1", model="m1")
    base = dict(telegram_token_env="T", allowed_users=[1], providers=[p],
                app_api=True, shell_enabled=True, browser_enabled=False,
                phone_enabled=False, mail_enabled=True, calendar_enabled=True)
    base.update(kw)
    return Config(**base)


def _block(cfg):
    return prompts.capabilities(cfg)


def _names(text):
    """Tool-shaped names in a sentence: lowercase words with underscores."""
    return {w for w in re.findall(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b", text)}


# ---- the guard, both directions -----------------------------------------

def test_the_typed_rules_name_no_tool_this_build_lacks():
    assert prompts.prompt_tool_problems(_cfg()) == []
    assert prompts.prompt_tool_problems(_cfg(shell_enabled=False)) == []


def test_a_planted_missing_tool_is_reported(monkeypatch):
    """The guard is not a no-op: a name the registry does not have fails."""
    planted = set(prompts.PROMPT_TOOLS) | {"invent_feature"}
    monkeypatch.setattr(prompts, "PROMPT_TOOLS", frozenset(planted))
    problems = prompts.prompt_tool_problems(_cfg())
    assert problems and "invent_feature" in problems[0]


def test_a_tool_the_config_switches_off_is_reported(monkeypatch):
    """The other direction: a typed rule naming shell while the config has
    the shell off is a claim the build cannot keep."""
    planted = set(prompts.PROMPT_TOOLS) | {"shell"}
    monkeypatch.setattr(prompts, "PROMPT_TOOLS", frozenset(planted))
    assert prompts.prompt_tool_problems(_cfg()) == []      # shell is on
    problems = prompts.prompt_tool_problems(_cfg(shell_enabled=False))
    assert problems and "shell" in problems[0] and "switches off" in problems[0]


# ---- the block is the live registry ------------------------------------

def test_the_block_lists_exactly_the_tools_the_schema_shows():
    cfg = _cfg()
    block = _block(cfg)
    shown = {t["function"]["name"] for t in prompts._front_view(cfg)}
    groups = set(tools.TOOLSETS) | {"ungrouped"}
    listed = set()
    for line in block.splitlines():
        if not line.startswith("- ") or ": " not in line:
            continue
        key, _, rest = line[2:].partition(": ")
        if key in groups:                    # a group line, not a switch
            listed |= {w.strip() for w in rest.split(",")}
    assert listed == shown
    # and every tool name in the block is one the build really has
    assert _names(block) <= prompts._known_tools()


def test_a_tool_that_is_off_is_described_as_off_not_invited():
    block = _block(_cfg())
    assert "Off until you ask with use_toolsets" in block
    assert "settings" in block and "admin" in block
    # the admin tools are named there, and none of them is in the live list
    assert "list_schedules" in block
    assert "list_schedules" not in {
        t["function"]["name"] for t in prompts._front_view(_cfg())}


def test_the_switches_follow_the_config_both_ways():
    off = _block(_cfg(shell_enabled=False, browser_enabled=False,
                      phone_enabled=False))
    assert "Shell is off" in off and "Browser is off" in off
    assert "Phone is off" in off
    assert "shell" not in {
        t["function"]["name"] for t in prompts._front_view(
            _cfg(shell_enabled=False))}
    on = _block(_cfg(shell_enabled=True, browser_enabled=True,
                     phone_enabled=True))
    assert "Shell is on" in on and "Browser is on" in on
    assert "Phone is on" in on


def test_the_prompt_is_the_rules_plus_the_generated_block():
    cfg = _cfg()
    system = prompts.front_system(cfg)
    rules = prompts.FRONT
    assert system.startswith(rules)              # the cacheable prefix holds
    assert system[len(rules):].lstrip("\n") == _block(cfg)


# WHAT PRODUCTION ACTUALLY SENDS. Agent._today_str() is "%A %Y-%m-%d", so a
# real turn sends "Wednesday 2026-12-16", twenty characters, not the bare
# "2026-12-16" this test used to pass. That ten-character gap is the whole
# difference between the guard and the thing it guards (12-16: the box built
# 17023 while this test measured 17013 and stayed green). Wednesday is the
# longest weekday, so this is the worst case, and _PROD_NOW is a 24h time.
_PROD_TODAY = "Wednesday 2026-12-16"
_PROD_NOW = "18:25"
_PROD_UTC = "2026-12-16 12:55"

# The zone value the app sends when the zone is not known to be his, as
# Agent._zone_for_prompt builds it. Named here so the budget test measures the
# real string.
_INFERRED_ZONE = ("Etc/UTC (inferred from the box, none configured: say you "
                  "are assuming it and ask him which zone he is in)")


def test_the_prompt_stays_within_its_budget():
    """The front prompt is paid on every turn. 17000 chars is the ceiling
    this change lands under (15879 typed + 1034 generated).

    Measured on the call the app actually makes, UTC instant included: a
    budget test that leaves out a value every real turn passes is a check
    that cannot fire (12-16: the UTC clause took the shipped prompt to
    17007 while this test read 16976).

    TWO CEILINGS, ONE PER CASE (main 12-16). The common path is what every
    turn pays, so it gets no slack: 17070, and a correct zone lands at 17060.
    The inferred-zone note (the zone is the box's own, or missing) is longer
    by construction and only ever appears when the zone is not known to be
    his, so it has its own ceiling. One ceiling raised to fit the worst case
    would hand every ordinary turn 150 characters of slack it spends
    silently, and a budget with slack in it stops measuring anything.

    WHY 17070 AND 17162 (12-16, bisected by the gate to 858fc8da). That
    commit does not touch prompts.py: it changes
    tools.front_default_toolsets() to keep the people group on for the front,
    where it was off, and toggling that group moves this prompt by exactly
    71 characters, which is that group's tools in the front schema. The
    budget is the stale side, and the commit argues it: filter_tools drops a
    group's tools from the schema, so a front turn never sees send_person and
    no model can ask for a group it has never seen, while a worker is refused
    outright - so "tell Priya X" had no path at all before it. The cost was
    measured and stated: 2782 bytes on a schema of 7469, 37% more per front
    call. Inferred moves by the same 71 and sits only 150 above common, so it
    would have failed by two the moment common moved; it is raised with it.
    Hinglish is left alone at 17250: it measures 17178, which fits.

    WHAT THIS CAUGHT (12-16): the test was green while his box was over the
    ceiling, because it built the prompt with a bare date and production
    sends a weekday with it. A budget test that measures a string no turn
    sends cannot fail on production growth - the same class as a check that
    cannot go red. It now builds the date the way Agent._today_str does.

    History, with dates, so the numbers in the record are not floating: at
    88ffcfab this test was red at 17013 against 17000. Main's prompt then
    shrank, and at 6f28867f the bare-date string read 16960 while the
    production-shaped one read 17001 - green on the harness string, one
    character over on the real one."""
    cfg = _cfg()
    common = prompts.front_system(cfg)
    # THE TURN'S VALUES LEFT THIS STRING (12-19): the date, the instant, the
    # zone and the block id used to be written inside it, which is exactly why
    # it could never be cached. They are prompts.now_block() now, rendered
    # after the stable head, so this ceiling no longer moves with a weekday or
    # a zone note - the message budget below measures those.
    assert "Now, for this turn" in common        # the rules name that line
    # +48 for the recipes group, measured rather than assumed: the group line
    # "- recipes: recipe_list, recipe_run, recipe_save" is 48 bytes of the
    # 17108 this string now measures. A recipe is a named list of steps that
    # RUNS, which no existing group held (a schedule freezes a prompt, a skill
    # is text to read), so it earns its own line rather than riding on tasks.
    # +51 for the world group, measured rather than assumed: the line
    # "- world: convert, date_math, weather" is 37 bytes plus its newline, and
    # it earns its own line the way recipes did. Three facts a model answers
    # from its head and gets wrong (row 62 breadth; row 10 is the weekday it
    # got wrong), so each is a tool with a handler rather than prompt text.
    # 17650 (main 12-17): the budget was pinned at 17179 by 52de13c4 and the
    # prompt then grew 462, of which 445 is rule 14's remind-versus-schedule
    # passage from 66ea0d04 - the rule that stops a reminder being described
    # instead of set. The ruling was to pay for it rather than compress it,
    # with the duplicate sentence in that passage removed (the same rule was
    # said twice) and the number raised to 17650. Measured at 17575 after the
    # trim, so there is 75 of headroom, not slack: the next feature to add
    # prompt text has to argue for it the way this one did.
    #
    # 17862 (12-18, tool_search offered): 6 characters, measured, for the name
    # that joins the ungrouped line of the capability block. It belongs in the
    # line because the front is now actually offered the tool: the alternative
    # was leaving a capability out of the only place the model reads them,
    # which is the defect that made the tool unreachable in the first place.
    #
    # 17876 (12-18, fact_history offered): 14 characters, measured, for the
    # name that joins the memory line of the same block - the same argument as
    # tool_search's, one rung down. fact_history came back onto the front
    # schema after being taken off on 12-17 as a byte move, and a tool the
    # front is offered but the prompt never names is a tool the model will
    # never think of. Measured 17866 after it, so 10 bytes of headroom, the
    # same allowance the tool_search change left rather than a fitted number.
    #
    # 17850 (12-17, the untrusted-block id): 200 characters for the sentence
    # that names this turn's block id, which is what lets the model tell a
    # block this harness sent from text imitating one. Measured at 17775 after
    # it, so the same 75 of headroom. The argument is the same shape as rule
    # 14's: the wrapper's own escape was bypassable (text starting with the
    # marker came back unwrapped), and a marker the content can name is not a
    # marker. Compressing this to nothing would leave the id in the tag and
    # nothing telling the model what to do with it.
    # 18062 (12-18, the per-tool tax, measured): the capability block is
    # 1,254 bytes of a 17,862 prompt and 899 of those are per-tool
    # enumeration - 35 tool names at 25.7 bytes each. Every tool added from
    # here would otherwise discover the ceiling by failing against it, one
    # lane at a time. Raised by 200, which is eight more tools of headroom,
    # argued once. Measured at 17775 plus the block's own changes, so the
    # headroom is the raise minus what the block grew.
    #
    # The same commit cut 240 bytes out of the block rather than arguing for
    # them: the hidden-groups line named every tool inside settings and admin,
    # which a model cannot call without enabling the group first, so the group
    # name is the part it can act on. It also dropped "people" from that line,
    # where it had been named as off while its tools sat on their own line -
    # the block telling the model a group was switched off while listing it.
    # 17930 (12-19): the values that used to ride rule 7 and the first
    # paragraph are gone from this string, and the two pointers that replaced
    # them cost 136 characters (the id paragraph names the line, and rule 7
    # names it instead of carrying the clock). Measured 17920, so the ceiling
    # follows the measurement down to measurement plus 10 rather than keeping
    # 142 characters of slack that nothing would spend visibly.
    # 17946 (12-21, D of the no-commands work): mark_new_topic is on the
    # memory line of the capability block, which is ", mark_new_topic" - 16
    # characters on every front turn, measured 17936 against 17920 before it.
    # The ceiling follows the measurement plus 10, the same rule as the raise
    # above it: the per-tool tax is real and is paid per tool, not absorbed.
    # 18001 (12-21, the six no-commands patches combined): common
    # measures 17991 with work_state, his_things, change and
    # mark_new_topic on the front, so the ceiling is the measurement
    # plus the same 10 bytes of headroom as the raises above it.
    # 18011 (12-23, #369): day_view joins his_things on the capability
    # block's line for his own record, ", day_view" - 10 characters on every
    # front turn, measured 18001 against 17991 before it. The ceiling follows
    # the measurement plus 10, the same rule as the raises above.
    assert len(common) < 18011
    # the zone's note is on the turn's own line now, not in the typed prompt
    inferred = prompts.now_block(_PROD_TODAY, _INFERRED_ZONE, _PROD_NOW,
                                 _PROD_UTC)
    # the longer line is the one with the note in it, not a longer zone name
    assert "inferred from the box" in inferred, inferred[:400]
    assert len(inferred) > len(prompts.now_block(_PROD_TODAY, "Asia/Calcutta",
                                                 _PROD_NOW, _PROD_UTC))
    # and the language clause has its own ceiling, the same way: it appears
    # only when he wrote in Hindi or Hinglish
    hinglish = prompts.front_system(
        cfg, lang_clause="He wrote in Hinglish: answer in Hinglish, the same "
                         "Hindi-English mix in Roman script he uses, never a "
                         "formal Hindi translation.")
    assert "He wrote in Hinglish" in hinglish, hinglish[-400:]
    # 18058 (12-19): it moves with common, which grew 136 for the two
    # pointers that name the turn's line. Measured 18048, 128 over common, so
    # the same 10 bytes of headroom as the line above.
    # 18074 (12-21): common's +16 for mark_new_topic, and this line is 128
    # over common by construction, so it moves with it.
    # 18129 (12-21): common's +61 over base for the four tools, and
    # this line is 128 over common by construction.
    # 18139 (12-23, #369): common's +10 for day_view, and this line is 128
    # over common by construction.
    assert len(hinglish) < 18139    # 18129 measured, 128 over common
    # the generated part is small next to the typed rules
    assert len(_block(cfg)) < 1400


def test_the_block_is_byte_stable_for_the_same_config():
    """A prompt that shifts between turns breaks provider prefix caching."""
    assert _block(_cfg()) == _block(_cfg())


def test_the_moved_tools_are_named_where_the_front_can_find_them():
    """delegate_group and history_search left the front block for the byte
    budget; the prompt must still tell the front where they are."""
    block = _block(_cfg())
    assert "delegate_group" in block and "history_search" in block
    assert "admin" in block and "use_toolsets" in block


#: What a real front turn sends as its system message, measured, not a
#: string that looks like it. The typed prompt above is bounded on its own
#: (17850); this is the whole message the model is handed, which is the typed
#: prompt plus the blocks agent._front_messages adds: the weekdays ahead, the
#: phone line, the ruled-out list, today's notes, the owner profile, kept
#: facts, running tasks, and the summary block when there is one.
#:
#: MEASURED 12-17 at 4cee94a2, empty store, no summary: 19333. The typed
#: prompt alone was 17775, so 1558 of what a turn pays was outside every
#: budget this file had. The ceiling is that measurement plus 150, which is
#: one sentence of the size of the summary line (118) with room for a date or
#: zone rollover - not a round figure, and not a rule's worth: rule 14 alone
#: is 346, so a new rule cannot slip in here without its own argument.
SYSTEM_BUDGET = 19845


def test_the_whole_system_message_stays_within_its_budget(tmp_path):
    """The budget above bounds a string the product sends.

    THE DEFECT THIS CLOSES (12-17): the typed-prompt budget was green while
    the prompt told the model to call `history_detail`, a tool a later change
    had renamed - every tool test passed, because the tool was fine and the
    sentence pointing at it was not. Nothing built the message a turn
    actually sends, so nothing could see it. A test that builds a string the
    product does not send measures a product that does not exist."""
    import tempfile
    from datetime import datetime, timedelta, timezone
    from test_core import make_app

    app, srv = make_app(tempfile.mkdtemp(), [])
    app.cfg.timezone = "Asia/Calcutta"
    now = datetime(2026, 12, 17, 9, 5, tzinfo=timezone(timedelta(hours=5,
                                                                minutes=30)))
    app._local_now = lambda ts=None: now
    app.store.add_message("chat", "user", "hello")
    system = app._front_messages("what did i say")[0]["content"]
    srv.stop()
    assert len(system) < SYSTEM_BUDGET, (
        f"the front system message is {len(system)} characters against "
        f"{SYSTEM_BUDGET}. The typed prompt has its own budget; this one "
        "counts the blocks agent._front_messages adds on top of it.")
    # THE VALUES ARE IN THE MESSAGE, WHICH IS WHERE THEY NOW HAVE TO BE
    # (12-19): the date, the instant and the zone left the typed prompt so a
    # provider can cache the head, and this is the check that they did not
    # leave the message. Measured 19695 with the line, against 19333 before
    # it moved: the +362 is the block that carries the date, the instant, the
    # zone and the block id, plus the 136 the two pointers cost the rules.
    assert f"Today is {now.strftime('%A %Y-%m-%d')}" in system, (
        "the message carries no date: the turn's line was dropped")
    assert f"and his time is {now.strftime('%H:%M')}" in system, (
        "the message carries no instant: the turn's line was dropped")
    # every tool this message names has to exist in this build: the sentence
    # naming a way back is the thing that rotted, so it is checked here and
    # not only in the typed prompt above
    assert _names(system) <= prompts._known_tools()


#: The two blocks in the system message that grow with HIM rather than with
#: code, both measured at their caps on 12-17 at 4cee94a2:
#:   empty store, no summary      19333   (the number above)
#:   profile at CORE_MEMORY_CAP   21403   (+2070)
#:   profile + summary at cap     24143   (+2740 more)
#: The ceiling is the last measurement plus the same 150 the first one gets.
#: This is the only part of the prompt that can double over a year without
#: anyone editing a rule, which is why it gets its own number rather than
#: riding on the others: the profile grows every time he tells us something
#: and the summary grows every time the chat folds.
#: 24655 (12-19): the same +362 the turn's own line added to the message
#: above, measured on this block rather than assumed to match.
SYSTEM_BUDGET_HIS = 24655


def test_the_message_stays_within_budget_with_his_own_blocks_full(tmp_path):
    """The profile and the summary are the parts that grow with him.

    core_memory has a write-time cap (tools.CORE_MEMORY_CAP) and the summary
    has cfg.summary_cap, but neither was asserted as a PROMPT cost, so a
    raised cap would have moved the prompt with nothing to notice. Both are
    filled to their caps here and the whole message is measured."""
    import tempfile
    from datetime import datetime, timedelta, timezone
    from test_core import make_app

    assert tools.CORE_MEMORY_CAP == 2000, (
        "the profile cap moved: the system-message budget below is measured "
        "with the profile at exactly this size, so both numbers move together")
    app, srv = make_app(tempfile.mkdtemp(), [])
    app.cfg.timezone = "Asia/Calcutta"
    now = datetime(2026, 12, 17, 9, 5, tzinfo=timezone(timedelta(hours=5,
                                                                minutes=30)))
    app._local_now = lambda ts=None: now
    app.store.add_message("chat", "user", "hello")
    app.store.kv_set("core_memory",
                     ("he prefers aisle seats and tea. "
                      * 200)[:tools.CORE_MEMORY_CAP])
    app.store.chat_summary_set(("He talked about the roof. "
                                * 200)[:app.cfg.summary_cap], 1)
    system = app._front_messages("what did i say")[0]["content"]
    srv.stop()
    assert len(system) < SYSTEM_BUDGET_HIS, (
        f"the front system message is {len(system)} characters against "
        f"{SYSTEM_BUDGET_HIS} with his profile and the summary at their caps")
    assert _names(system) <= prompts._known_tools()


#: HIS BOX, not a fresh one. The bounds above measure an empty store with the
#: profile and the summary at their caps, which is a box nobody runs: he has a
#: populated profile, a full memory block and facts he pinned. Measured 12-17
#: at 28af564a with the container filled rather than the ranker pinned - the
#: recall functions return fixed lines, so the assertion is about the block's
#: size and not about which facts came back:
#:   empty store                                    19556
#:   profile + summary at their caps                24215
#:   ... plus 20 memory lines                       26248   (+2033)
#:   ... plus 40 pinned facts                       30325   (+4077)
#: So the two ceilings above are 6 to 11 thousand characters short of the box
#: he actually runs, which is why this one exists rather than being folded
#: into them. The ceiling is the measurement plus 150, the same margin.
SYSTEM_BUDGET_BOX = 30475

#: One memory line of a realistic length: the block caps at 20 of them and the
#: pinned block at 40, and both are lines about him, not labels.
_MEM_LINE = ("he prefers an aisle seat on flights over three hours and tea "
             "in the morning, not coffee")


def test_the_message_stays_within_budget_on_his_own_box(tmp_path):
    """The block that grows with him, measured filled to its limits.

    The recall functions are replaced with fixed lines on purpose: the test
    asserts the size of the container, and pinning which facts the ranker
    chose would make it a ranker test that fails for the wrong reason."""
    import tempfile
    from datetime import datetime, timedelta, timezone
    from test_core import make_app

    app, srv = make_app(tempfile.mkdtemp(), [])
    app.cfg.timezone = "Asia/Calcutta"
    now = datetime(2026, 12, 17, 9, 5, tzinfo=timezone(timedelta(hours=5,
                                                                minutes=30)))
    app._local_now = lambda ts=None: now
    app.store.add_message("chat", "user", "hello")
    app.store.kv_set("core_memory",
                     ("he prefers aisle seats and tea. "
                      * 200)[:tools.CORE_MEMORY_CAP])
    app.store.chat_summary_set(("He talked about the roof. "
                                * 200)[:app.cfg.summary_cap], 1)
    app.store.memory_dump = lambda limit=40, now=None: [
        f"{_MEM_LINE} ({i})" for i in range(20)]
    app.store.recall_answer = lambda q: []
    app.store.pinned_facts = lambda limit=40: [
        f"{_MEM_LINE} (kept {i})" for i in range(40)]
    system = app._front_messages("what did i say")[0]["content"]
    srv.stop()
    assert len(system) < SYSTEM_BUDGET_BOX, (
        f"the front system message is {len(system)} characters against "
        f"{SYSTEM_BUDGET_BOX} on a box with his profile, a full memory block "
        "and his pinned facts")
