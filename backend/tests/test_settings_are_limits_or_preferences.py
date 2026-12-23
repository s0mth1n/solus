"""VISION rule 49: settings exist only for safety limits and his own
preferences, and those change in plain words. Each setting says which it is,
so a plumbing knob cannot join the table without a deliberate kind."""
from stick import settings
from test_core import make_app

PLAIN = {"quiet_hours": "23-07", "voice": "on", "brief": "07:30",
         "cap": "5", "shell": "off", "browser": "off",
         "allowlist": "424242"}


def test_every_setting_is_a_limit_or_a_preference():
    for key, spec in settings.SPECS.items():
        assert spec.get("kind") in ("limit", "preference"), key


def test_every_setting_changes_in_plain_words(tmp_path):
    app, srv = make_app(tmp_path, [])
    try:
        plain = dict(PLAIN, model=app.cfg.providers[0].name)
        assert set(plain) == set(settings.SPECS), (
            "a setting has no plain value in this test: "
            f"{sorted(set(settings.SPECS) ^ set(plain))}")
        for key, value in plain.items():
            ok, new, err = settings.parse(app.cfg, key, value)
            assert ok, (key, err)
    finally:
        srv.stop()


def test_the_plain_words_tool_names_every_setting():
    """The set_setting tool is how a sentence reaches a setting; a key it
    does not name is reachable only some other way."""
    from stick import tools
    fn = next(t["function"] for t in tools.FRONT_TOOLS
              if t["function"]["name"] == "set_setting")
    for key in settings.SPECS:
        assert key in fn["description"], key


def test_no_setting_is_changed_by_a_command():
    """The commands that used to change a setting are gone; only /start and
    /help remain on Telegram."""
    from stick.agent import Stick
    names = {c[0] for c in Stick.COMMANDS}
    assert not names & {"/model", "/voice", "/style", "/quiet", "/cap",
                        "/brief"}, names
    assert names == {"/start", "/help"}, names
