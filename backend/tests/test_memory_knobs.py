import pytest
from stick.config import Config, Provider, load
from stick import dream, memfiles
from stick.store import Store


def _c():
    return Config(telegram_token_env="T", allowed_users=[1],
                  providers=[Provider(name="p", base_url="https://x",
                                      api_key_env="K", model="m")])


def test_defaults_and_validation(tmp_path):
    c = _c()
    assert (c.roll_every, c.summary_cap, c.recall_limit) == (30, 2500, 8)
    c.summary_cap = 10
    with pytest.raises(ValueError, match="summary_cap"):
        c.validate()


def test_apply_tuning_reaches_modules(tmp_path):
    c = _c()
    c.dream_max_add, c.memfile_versions, c.constraints_max, c.recall_limit = 2, 3, 2, 1
    c.apply_tuning()
    try:
        assert dream.MAX_ADD == 2 and memfiles.KEEP_VERSIONS == 3
        st = Store(str(tmp_path))
        st.constraint_add("a"); st.constraint_add("b")
        with pytest.raises(ValueError):
            st.constraint_add("c")
        st.remember("fact", "tea is good"); st.remember("fact", "tea is hot")
        assert len(st.recall("tea")) == 1
    finally:
        _c().apply_tuning()


def test_yaml_section(tmp_path):
    p = tmp_path / "config.yaml"
    BASE = "services:\n  app_api: true\ntelegram_token_env: T\nallowed_users: [1]\nproviders:\n  - name: p\n    base_url: https://x\n    api_key_env: K\n    model: m\n"
    p.write_text(BASE + "memory:\n  roll_every: 7\n  recall_limit: 3\n")
    c = load(str(p))
    assert c.roll_every == 7 and c.recall_limit == 3 and c.summary_cap == 2500
    p.write_text(BASE + "memory:\n")           # empty section is fine
    assert load(str(p)).roll_every == 30


def test_nightly_due_rules_via_jobs_table(tmp_path):
    """The nightly prune's due rules on the scheduler table: a cron slot at
    the configured hour, a catch-up window from nightly_catch_up, and
    nothing when the hour is off.

    The time is a literal local noon, and each due assertion is derived from
    the job's own cron and grace rather than from a magic age, so a change to
    either fails the assertion that names it.

    What it pins: the grace (20h with catch-up on, shortened with it off) and
    that the registered cron is BUILT from the configured hour - hardcoding
    "0 4 * * *" in the product fails here. What it deliberately does not pin:
    the default value of nightly_hour. The test sets the hour itself, so
    changing the product default from 3 to 4 leaves this green, and that is
    by choice: 3am versus 4am is a product decision, not a rule to protect.
    (An earlier report of mine claimed the hour mutation went red; what went
    red was the wiring, not the default - corrected here.)"""
    from datetime import datetime
    from test_core import make_app
    from stick import cron as cronmod
    app, srv = make_app(tmp_path, [])
    # a fixed LOCAL noon, never the wall clock: with the real clock between
    # 23:00 and 03:00 the gap since the last 03:00 slot is past the 20-hour
    # grace, so the catch-up assertion failed for four hours every night on
    # every head (REG-706)
    now = datetime(2026, 5, 12, 12, 0, 0).timestamp()

    app.cfg.nightly_hour = 3
    app.cfg.nightly_catch_up = True
    app._jobs_spec()
    job = [j for j in app.store.jobs_all() if j["name"] == "nightly_prune"][0]
    assert job["cron"] == "0 3 * * *", f"nightly cron changed: {job['cron']!r}"
    grace = float(job["grace_s"])
    assert grace == 20 * 3600, f"nightly catch-up grace changed: {grace:.0f}s"
    # NEVER RAN, SLOT INSIDE THE GRACE (12-19, #34): a fresh install is a box
    # that was down for its whole history, so its first pass catches up like a
    # late one. At this fixed noon the 03:00 slot is nine hours old, inside the
    # 20-hour window, and the first nightly pass runs instead of waiting a
    # day. This assertion used to read "anchored, not due immediately", which
    # was the behaviour #34 changed: the slot was asked for after `now`, so it
    # was always in the future and a fresh box lost a day. The past-grace side
    # is pinned in tests/test_a_fresh_install_catches_up_its_first_night.py.
    assert app._job_due(job, now), \
        "a job that never ran, with its slot inside the grace, is due"
    # the slot after last_run, from the job's own cron, inside its grace
    last = now - 26 * 3600
    slot = cronmod.cron_next(job["cron"], after=last)
    assert now - slot <= grace, (
        f"the fixture is outside the grace window: the slot is "
        f"{now - slot:.0f}s old and grace is {grace:.0f}s")
    job["last_run"] = last
    assert app._job_due(job, now), \
        "a missed slot inside grace is due (catch-up on)"
    # catch-up off: the same slot is past the window, so it is skipped
    app.cfg.nightly_catch_up = False
    app._jobs_spec()
    job = [j for j in app.store.jobs_all() if j["name"] == "nightly_prune"][0]
    eff = max(float(job["grace_s"] or 0),
              2 * max(5, getattr(app.cfg, "jobs_poll_s", 60)))
    job["last_run"] = last
    assert now - slot > eff, (
        f"catch-up off must shorten the window: it still covers the "
        f"{now - slot:.0f}s-old slot (effective grace {eff:.0f}s)")
    assert not app._job_due(job, now), \
        "catch-up off: a slot past grace is skipped"
    # hour off: the nightly job is not registered at all (weekly_backup
    # is a separate job with its own schedule, it stays)
    app.cfg.nightly_hour = -1
    app._jobs_spec()
    names = [j["name"] for j in app.store.jobs_all()]
    assert "nightly_prune" not in names, \
        "hour off must remove the nightly job entirely"
    assert "weekly_backup" in names, \
        "hour off must leave the other jobs alone"
    srv.stop()


import pytest as _pytest_env


@_pytest_env.fixture(autouse=True)
def _provider_keys_this_file_needs(monkeypatch):
    """The providers built here name these env vars, so the file states them
    rather than inheriting whatever the shell carries.  monkeypatch unsets
    them after every test.  (A clean sandbox raised "all providers
    unavailable" for a file that leaned on the shell - verifier 12-11.)"""
    for _v in ['K']:
        monkeypatch.setenv(_v, "test-key")
