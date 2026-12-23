"""Chat-bot-only defaults (owner 12-09): no app API, no phone control."""
from stick.config import Config


def test_app_api_and_phone_are_off_by_default():
    c = Config(telegram_token_env="TG", allowed_users=[1], providers=[])
    assert c.app_api is False
    assert c.phone_enabled is False


def test_deploy_check_reports_missing_token_and_keys(tmp_path, monkeypatch, capsys):
    from stick import __main__ as m
    cfgp = tmp_path / "c.yaml"
    cfgp.write_text(open("config.example.yaml").read().replace(
        "data_dir:", "data_dir: " + str(tmp_path / "d") + " #", 1))
    for k in ("STICK_TG_TOKEN", "STICK_TG_ENABLED", "OPENROUTER_API_KEY",
              "NVIDIA_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    assert m.check(str(cfgp)) == 1
    monkeypatch.setenv("STICK_TG_ENABLED", "1")
    monkeypatch.setenv("STICK_TG_TOKEN", "x")
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    # a deploy answers one person: with no allowlist and strangers ignored
    # the bot would run and be unreachable, so the preflight says so
    capsys.readouterr()
    assert m.check(str(cfgp)) == 1
    assert "allowed_users is empty" in capsys.readouterr().out
    monkeypatch.setenv("STICK_TG_ALLOWED_USERS", "123456789")
    capsys.readouterr()
    assert m.check(str(cfgp)) == 0
    assert "ok" in capsys.readouterr().out


def test_deploy_check_parses_a_comma_separated_allowlist_and_reports_it(
        tmp_path, monkeypatch, capsys):
    """Two Telegram ids, one per account (owner 12-16). The deploy path must
    take a comma-separated list and the preflight must say how many it
    parsed, so a deploy cannot silently end up with one reachable id."""
    from stick import __main__ as m
    cfgp = tmp_path / "c.yaml"
    cfgp.write_text(open("config.example.yaml").read().replace(
        "data_dir:", "data_dir: " + str(tmp_path / "d") + " #", 1))
    monkeypatch.setenv("STICK_TG_ENABLED", "1")
    monkeypatch.setenv("STICK_TG_TOKEN", "x")
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    monkeypatch.setenv("STICK_TG_ALLOWED_USERS", "5116359288,9122631700")
    capsys.readouterr()
    assert m.check(str(cfgp)) == 0
    out = capsys.readouterr().out
    assert "telegram allowlist: 2 id(s) parsed" in out, out
    assert "5116359288" in out and "9122631700" in out
    # spaces after the comma are fine too
    monkeypatch.setenv("STICK_TG_ALLOWED_USERS", "5116359288, 9122631700")
    capsys.readouterr()
    assert m.check(str(cfgp)) == 0
    assert "2 id(s) parsed" in capsys.readouterr().out
