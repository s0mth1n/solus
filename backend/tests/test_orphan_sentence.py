"""What the reconnect line may claim, and the number it may name.

Measured on the box 2026-12-17 01:29:39Z: the orphan was detected 70 s after
the last checkpoint and the line told him "anything from the last few minutes
was saved nowhere else". "The last few minutes" was a guess and "saved nowhere
else" was not true - the app still held the deleted WAL open at that moment.

The line now names the checkpoint period it can prove. These tests drive the
real branch in the alive loop with the period moved, and the value is read at
call time so patching the module attribute is enough (a module-level binding
would freeze it at import and only a reload would move it - the trap gate 7 hit).
"""
from test_core import make_app, run, _texts


def _app(tmp_path):
    return make_app(tmp_path, {"front": [{"content": "ok"}] * 4,
                               "memory": [{"content": "NOTHING"}] * 4,
                               "quick": [{"content": "ok"}] * 4})


def _one_pass(app, ok=True):
    """Run the alive loop exactly once with the store reported orphaned."""
    app.store.orphaned = lambda: {"targets": ["stick.db-wal"]}
    app.store.reopen = lambda why: {"ok": ok, "err": ""}

    def beat(name):
        app._stopping = True          # one pass, then the loop exits

    app._beat = beat
    run(app._alive_loop())


def _line(app):
    texts = _texts(app)
    assert texts, "the orphan branch said nothing"
    return texts[-1]


def test_the_line_names_the_checkpoint_period_it_can_prove(tmp_path, monkeypatch):
    import stick.store as store_mod
    app, srv = _app(tmp_path)
    monkeypatch.setattr(store_mod, "WAL_CHECKPOINT_PERIOD_S", 300)
    _one_pass(app)
    srv.stop()
    line = _line(app)
    # THE WHOLE LINE, NOT A PHRASE FROM THE MIDDLE (gate 7, 12-17): a substring
    # assertion stayed green on "up to 5 minutes minutes" because both halves
    # were true of the doubled string. This is the sentence he reads, so it is
    # compared exactly.
    assert line == (
        "My database connection lost the files it was writing to. Anything "
        "since my last checkpoint, up to 5 minutes, is not in the database "
        "any more. I have reconnected, and this is the only copy now."), line


def test_a_period_that_is_not_whole_minutes_is_said_in_seconds(tmp_path, monkeypatch):
    import stick.store as store_mod
    app, srv = _app(tmp_path)
    monkeypatch.setattr(store_mod, "WAL_CHECKPOINT_PERIOD_S", 90)
    _one_pass(app)
    srv.stop()
    line = _line(app)
    assert line == (
        "My database connection lost the files it was writing to. Anything "
        "since my last checkpoint, up to 90 seconds, is not in the database "
        "any more. I have reconnected, and this is the only copy now."), line


def test_a_failed_reopen_does_not_claim_the_store_came_back(tmp_path):
    app, srv = _app(tmp_path)
    _one_pass(app, ok=False)
    srv.stop()
    line = _line(app)
    assert line == (
        "My database connection lost the files it was writing to and could not "
        "reconnect. Nothing I save is reaching the disk until this is fixed."), line


def _expected(win):
    return ("My database connection lost the files it was writing to. Anything "
            f"since my last checkpoint, up to {win}, is not in the database "
            "any more. I have reconnected, and this is the only copy now.")


def test_one_minute_is_singular(tmp_path, monkeypatch):
    """60 s is the value the rule routes to the minutes arm, so it is the edge
    that has to be pinned - the plural is what it would get wrong."""
    import stick.store as store_mod
    app, srv = _app(tmp_path)
    monkeypatch.setattr(store_mod, "WAL_CHECKPOINT_PERIOD_S", 60)
    _one_pass(app)
    srv.stop()
    assert _line(app) == _expected("1 minute"), _line(app)


def test_seconds_just_below_the_minute_edge_are_exact(tmp_path, monkeypatch):
    """47 s is legal, below the arm, and not a round number: the seconds arm
    must pass it through unchanged."""
    import stick.store as store_mod
    app, srv = _app(tmp_path)
    monkeypatch.setattr(store_mod, "WAL_CHECKPOINT_PERIOD_S", 47)
    _one_pass(app)
    srv.stop()
    assert _line(app) == _expected("47 seconds"), _line(app)
