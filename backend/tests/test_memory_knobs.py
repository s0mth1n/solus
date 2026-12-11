import pytest
from solus.config import Config, Provider, load
from solus import dream, memfiles
from solus.store import Store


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
    """The nightly prune's due rules, now expressed on the scheduler
    table: cron slot at the configured hour, catch-up window from
    nightly_catch_up, nothing when the hour is off."""
    import time
    from test_core import make_app
    app, srv = make_app(tmp_path, [])
    now = time.time()

    app.cfg.nightly_hour = 3
    app.cfg.nightly_catch_up = True
    app._jobs_spec()
    job = [j for j in app.store.jobs_all() if j["name"] == "nightly_prune"][0]
    assert job["cron"] == "0 3 * * *" and job["grace_s"] == 20 * 3600
    # never ran: anchored, not due immediately
    assert not app._job_due(job, now)
    # slot missed 2h ago, catch-up on: due
    job["last_run"] = now - 26 * 3600
    assert app._job_due(job, now)
    # catch-up off: a slot missed past grace is skipped
    app.cfg.nightly_catch_up = False
    app._jobs_spec()
    job = [j for j in app.store.jobs_all() if j["name"] == "nightly_prune"][0]
    job["last_run"] = now - 26 * 3600
    assert not app._job_due(job, now)
    # hour off: the nightly job is not registered at all (weekly_backup
    # is a separate job with its own schedule, it stays)
    app.cfg.nightly_hour = -1
    app._jobs_spec()
    names = [j["name"] for j in app.store.jobs_all()]
    assert "nightly_prune" not in names   # off removes the job entirely
    assert "weekly_backup" in names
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
