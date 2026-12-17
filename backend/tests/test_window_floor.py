"""A box that cannot hold its own rules says so once, with the numbers.

Every front turn refuses with "I can't answer on this: what I have to send
needs about N tokens and X has M" when the window cannot hold the typed
rules plus the tool schemas. The floor is the same on every turn, so a box
configured below it spent every message rediscovering the same number and
never said what to change (main 12-18). It is measured at startup now, said
once, and the turn that hits it points back at that line.
"""
from solus import windowcheck


def test_a_window_below_the_floor_names_the_setting_to_raise():
    line = windowcheck.line(11750, "providers.primary", 8000)
    assert "cannot answer any turn" in line
    assert "11750" in line and "8000" in line, line
    assert "providers.primary" in line
    assert "Raise providers.primary" in line, line


def test_a_window_that_fits_says_nothing():
    assert windowcheck.line(11750, "providers.primary", 200000) == ""


def test_the_tools_alone_are_not_advice_to_raise_a_number():
    """When the schemas alone are over the window, raising the context below
    that cannot help, and the line says so instead of sending him round the
    same loop."""
    line = windowcheck.line(11750, "providers.primary", 8000,
                            tools_floor=20000)
    assert "tool schemas alone" in line, line
    assert "No context setting below that can send a message" in line, line
    assert "Raise providers.primary" not in line, line


def test_no_floor_measured_says_nothing():
    assert windowcheck.line(0, "providers.primary", 8000) == ""


def test_a_box_below_its_own_floor_leaves_one_boot_line(tmp_path):
    from test_core import make_app
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    try:
        for p in app.cfg.providers:
            p.context = 1200
            p.enabled = True
        app._boot_window_line = ""
        app._window_short = False
        app._note_window_floor()
        line = getattr(app, "_boot_window_line", "")
        assert line, "a box below its own floor said nothing"
        assert "cannot answer any turn" in line, line
        assert "tokens" in line, line
        assert getattr(app, "_window_short", False) is True
    finally:
        srv.stop()


def test_a_box_that_fits_says_nothing_at_all(tmp_path):
    from test_core import make_app
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    try:
        for p in app.cfg.providers:
            p.context = 200000
            p.enabled = True
        app._boot_window_line = ""
        app._window_short = False
        app._note_window_floor()
        assert getattr(app, "_boot_window_line", "") == ""
        assert getattr(app, "_window_short", False) is False
    finally:
        srv.stop()
