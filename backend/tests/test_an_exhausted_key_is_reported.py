"""VISION rule 86: when a shared key's daily allowance is spent, one line names
the key, when it is back, which jobs carry on on what (or wait), and use of
that key stops until the reset. A passing rate limit stays silent: rotation
past a minute limit is invisible (docs/KEY-POOL.md)."""
import asyncio
import time

from test_core import make_app

SECRET = "test"         # the value make_app puts in the keys' env var


def _app(tmp_path, two=True):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]},
                        two_providers=two)
    provs = app.cfg.providers
    provs[0].name = "nim"
    if two:
        provs[1].name = "nim-k2"
    provs[0].rpd = 1
    app.cfg.key_setaside_after = 1
    return app, srv


def _spend_daily(app):
    """Put the nim key at its daily cap and have it answer 429, as the call
    path does, inside a running loop so the line can go out."""
    async def go():
        app.llm._win_day["nim"] = [time.time()]
        app.llm._count_429(app.cfg.providers[0])
        for _ in range(20):
            await asyncio.sleep(0)
    asyncio.run(go())


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def _running(app, title):
    app.store.db.execute(
        "INSERT INTO tasks (title, brief, status, created) "
        "VALUES (?, ?, 'running', ?)", (title, title, time.time()))
    app.store.db.commit()


def test_an_exhausted_key_says_label_reset_jobs_and_fallback(tmp_path):
    app, srv = _app(tmp_path)
    try:
        _running(app, "Draft the newsletter")
        _spend_daily(app)
        lines = _texts(app)
        assert len(lines) == 1, lines
        line = lines[0]
        until = app.llm._setaside["nim"]
        assert "nim key" in line and "daily allowance" in line, line
        assert app.llm._when(until).split()[1] in line, line   # the clock
        assert '"Draft the newsletter" now runs' in line, line
        assert "on nim-k2" in line, line
        assert SECRET not in line.replace("test_", ""), line
    finally:
        srv.stop()


def test_the_report_is_said_once_per_exhaustion(tmp_path):
    app, srv = _app(tmp_path)
    try:
        _spend_daily(app)
        assert len(_texts(app)) == 1
        # the same set-aside read again, as a second 429 would queue it
        app.llm._key_out_events.append(
            {"label": "nim", "until": app.llm._setaside["nim"]})
        asyncio.run(app._say_key_out())
        assert len(_texts(app)) == 1, _texts(app)
    finally:
        srv.stop()


def test_a_passing_429_is_still_silent(tmp_path):
    app, srv = _app(tmp_path)
    try:
        async def go():
            app.llm._count_429(app.cfg.providers[0], retry_after=30)
            for _ in range(20):
                await asyncio.sleep(0)
        asyncio.run(go())
        assert app.llm._setaside.get("nim", 0) > time.time()  # set aside
        assert _texts(app) == [], _texts(app)                 # but not said
    finally:
        srv.stop()


def test_the_exhausted_key_is_not_used_until_reset(tmp_path, monkeypatch):
    app, srv = _app(tmp_path)
    try:
        _spend_daily(app)
        names = lambda: [p.name for p in
                         app.llm._available_inner(False, honor_pin=False)]
        for _ in range(10):
            assert "nim" not in names(), names()
        later = app.llm._setaside["nim"] + 5
        app.llm._win_day["nim"] = []
        monkeypatch.setattr(time, "time", lambda: later)
        assert "nim" in names(), names()
    finally:
        srv.stop()


def test_no_fallback_says_the_jobs_wait(tmp_path):
    app, srv = _app(tmp_path, two=False)
    try:
        _running(app, "Draft the newsletter")
        _spend_daily(app)
        lines = _texts(app)
        assert len(lines) == 1, lines
        assert "waits until then" in lines[0], lines
        assert "Draft the newsletter" in lines[0], lines
    finally:
        srv.stop()
