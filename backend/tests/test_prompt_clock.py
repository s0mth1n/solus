"""Dogfood 12-08 T8b + T3: the prompt carries today's weekday and date
and says to count relative dates from it; memory wording is third
person but replies speak to him as 'you'."""

from datetime import datetime, timezone
from types import SimpleNamespace

from solus import prompts
from solus.agent import Solus


def _app(tz="UTC"):
    a = object.__new__(Solus)
    a.cfg = SimpleNamespace(timezone=tz)
    return a


def test_today_str_carries_weekday_and_date():
    a = _app()
    # fixed clock: 2026-12-08 was a Tuesday
    ts = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc).timestamp()
    assert a._today_str(ts) == "Tuesday 2026-12-08"
    ts = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc).timestamp()
    assert a._today_str(ts) == "Monday 2026-12-14"


def test_today_str_uses_his_zone():
    a = _app("Asia/Kolkata")
    # 2026-12-08 23:30 UTC is already Wednesday the 9th in Kolkata
    ts = datetime(2026, 12, 8, 23, 30, tzinfo=timezone.utc).timestamp()
    assert a._today_str(ts) == "Wednesday 2026-12-09"


def test_front_prompt_directs_relative_date_math():
    """12-19: the date itself is on the turn's own line, and the rule names
    that line and still says to count from its weekday and date."""
    out = prompts.FRONT
    assert "The \"Now, for this turn\" line in this message gives today's" in out
    assert "counting from that exact weekday and date" in out
    block = prompts.now_block("Tuesday 2026-12-08", "UTC", "06:35")
    assert "Today is Tuesday 2026-12-08" in block


def test_front_prompt_speaks_to_him_not_about_him():
    out = prompts.FRONT.format(today="Tuesday 2026-12-08", tz="UTC",
                                 now="06:35", untrusted_id="unset")
    assert 'speak TO him' in out
    assert 'never about him as "he" or "his"' in out


def test_front_prompt_covers_versions_and_honest_retractions():
    """captest15 BC-10: a python-version answer came from model memory
    (wrong), and the correction never said the first was unverified."""
    out = prompts.FRONT.format(today="Tuesday 2026-12-08", tz="UTC",
                                 now="06:35", untrusted_id="unset")
    assert "version, release or status" in out
    assert "the first figure was unverified" in out


def test_the_front_prompt_carries_the_instant_not_only_the_date():
    """REG-147: the prompt carried the date and the zone and no time of day,
    so "what time is it right now" was answered from the model's guess -
    19:42 when it was 06:35, and 9:30 AM in New York when it was 7:56 PM
    there. An instant is a value the prompt has to hold; a conversion is
    arithmetic on it.

    12-19: the value is no longer written inside rule 7. It is rendered by
    prompts.now_block() after the stable head, because a clock inside the
    rules changed on every turn and cut the cacheable prefix to 301
    characters. The guarantee is the same one: the message carries the
    instant, beside the date and the zone, and a rule says what to do with
    it. Both halves are checked here - the rule, and the value."""
    from solus import prompts
    lines = [ln for ln in prompts.FRONT.splitlines()
             if "what time is it" in ln.lower()]
    assert lines, "no rule says what to do with the instant"
    rule = lines[0]
    assert "Now, for this turn" in rule, rule     # the rule names the value
    assert "convert" in rule.lower(), rule
    block = prompts.now_block("Tuesday 2026-12-08", "UTC", "06:35",
                              "2026-12-08 01:05", untrusted_id="a1b2c3d4")
    assert "Today is Tuesday 2026-12-08" in block
    assert "his time is 06:35, which is 2026-12-08 01:05 UTC" in block
    assert "His timezone is UTC" in block
    # the rules themselves carry no volatile value any more
    assert "{now}" not in prompts.FRONT and "{today}" not in prompts.FRONT
    assert "{tz}" not in prompts.FRONT
    assert "{untrusted_id}" not in prompts.FRONT
    # and one builder renders it for every lane: _system_parts is the only
    # place a system message is built, so a lane cannot lose the clock
    import inspect
    from solus import agent as ag
    code = inspect.getsource(ag)
    assert code.count("prompts.now_block(") == 1, code.count(
        "prompts.now_block(")
    assert "def _system_parts" in code[:code.index("prompts.now_block(")]


def test_a_time_in_another_zone_is_computed_not_recalled(tmp_path):
    """REG-149: the front said "New York is currently 9:30 AM (UTC-5)" when it
    was 7:56 PM there. The zone name is knowledge the model may supply; the
    conversion is arithmetic and has to come back computed, with the zone it
    converted into named, and with no offset baked in at build time."""
    import re
    from solus import tools
    from solus.store import Store
    from test_core import make_cfg, run

    class _App:
        cfg = None

        def _local_now(self):
            from datetime import datetime
            from zoneinfo import ZoneInfo
            return datetime.now(ZoneInfo("Asia/Kolkata"))

    cfg = make_cfg(tmp_path, [])
    app = _App()
    app.cfg = cfg
    # device_status is in FRONT_ADMIN (a worker's own catalog is the
    # exception, and this is not a worker): the admin block is closed by
    # default since 12-18, so the turn has to open it to reach the tool.
    ctx = tools.ToolContext(cfg, Store(str(tmp_path)))
    ctx.enabled_toolsets = set(tools.front_default_toolsets()) | {"admin"}
    out = run(tools.run_tool("device_status", {"zone": "America/New_York"},
                             ctx, app=app))
    assert "in America/New_York:" in out, out
    assert re.search(r"\d{2}:\d{2}", out), out
    # the same instant, two zones, both named
    assert "Asia/Calcutta" in out or "Asia/Kolkata" in out, out
    # an unknown zone is refused in words rather than guessed
    bad = run(tools.run_tool("device_status", {"zone": "Nowhere/Land"},
                             ctx, app=app))
    assert bad.startswith("error") and "IANA" in bad, bad
    # and no offset table is baked in anywhere: the zone db decides
    src = open(tools.__file__).read()
    assert "UTC-5" not in src and "UTC+5:30" not in src

def test_the_now_block_is_classified_fixed_so_it_is_never_dropped():
    """THE DROP GUARANTEE LIVES IN A DEFAULT NOBODY NAMED (12-19).

    The clock and the turn's id are correct only because the "Now, for this
    turn" block survives the fit: a message that has to shed blocks may drop
    what `sysprompt.classify` names, and anything it does not recognise is
    "fixed" and kept. So the guarantee rests on this block's head NOT being in
    the marker table - and if someone later adds a marker that matches it, or
    rewords the head, the clock becomes droppable and the rule that says his
    time is given, not recalled, silently stops holding. This asserts the
    property the block depends on, so that rewording it fails here.
    """
    from solus import prompts, sysprompt
    block = prompts.now_block("Tuesday 2026-12-08", "UTC", "06:35",
                              "2026-12-08 01:05", "abc123def456")
    assert "Now, for this turn" in block, block
    assert sysprompt.classify(block) == "fixed", sysprompt.classify(block)
