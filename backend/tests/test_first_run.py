"""First run: an empty box sets itself up in chat (12-16).

An empty data dir, the real front door, one question at a time. The config
file is written as each answer arrives, a restart in the middle resumes at
the same question, the key never comes back in a reply or the log, and the
last step is the doctor's report plus a real served turn.
"""
import json
import os

from tests.test_fixes import make_app, run
from solus import firstrun


def _boot(tmp_path, script=None):
    """An app in setup mode on an empty data dir."""
    app, srv = make_app(tmp_path, script or [])
    app._setup_mode = True
    cfg_path = tmp_path / "config.yaml"
    app.cfg._loaded_from = str(cfg_path)
    said = []

    async def say(text, reply_to=None, **kw):
        said.append(text)
        return True
    app._say = say
    return app, srv, cfg_path, said


def _ask(app, text, mid=1):
    run(app.handle({"text": text, "message_id": mid}))


def _setup_all(app, key="sk-or-v1-abcdef0123456789"):
    """The machine, then the four answers that make it his (row 105)."""
    _ask(app, "424242", 1)
    _ask(app, "openrouter", 2)
    _ask(app, key, 3)
    _ask(app, "app", 4)
    _ask(app, "Tester", 5)
    _ask(app, "Asia/Kolkata", 6)
    _ask(app, "22-6", 7)
    _ask(app, "smart", 8)
    return key


def test_an_empty_box_asks_one_question_at_a_time(tmp_path):
    app, srv, cfg_path, said = _boot(tmp_path)
    greet = firstrun.opening(app)
    srv.stop()
    assert "not set up yet" in greet and "Who may talk" in greet
    assert not cfg_path.exists()          # nothing written before an answer
    # and a message that is not an answer gets the question again
    _ask(app, "hello")
    assert "does not look like a Telegram user id" in said[-1]


def test_each_answer_is_written_and_inferred_values_are_not_asked(tmp_path):
    app, srv, cfg_path, said = _boot(tmp_path)
    _ask(app, "424242")
    text = cfg_path.read_text()
    assert "allowed_users: [424242]" in text
    # inferred and written at once, so the box is never without a zone or
    # quiet hours even if setup stops here; row 105 has him confirm both
    # later, one word keeps the guess
    assert "timezone:" in text and "quiet_start: 23" in text
    assert "data" in text
    assert "Which model provider" in said[-1]       # the next question
    srv.stop()


def test_a_restart_in_the_middle_resumes_at_the_same_question(tmp_path):
    app, srv, cfg_path, said = _boot(tmp_path)
    _ask(app, "424242")
    _ask(app, "groq")
    srv.stop()
    st = firstrun.load(str(app.cfg.data_dir))
    assert st.get("provider") == "groq"
    # a fresh process on the same data dir asks for the key, not the id
    app2, srv2, cfg2, said2 = _boot(tmp_path)
    _ask(app2, "hello again")
    srv2.stop()
    assert "Paste the API key for groq" in said2[0]
    assert "Who may talk" not in said2[0]


def test_the_key_never_comes_back_and_is_not_in_the_config(tmp_path):
    app, srv, cfg_path, said = _boot(tmp_path)
    key = "sk-or-v1-secretvalue0123456789"
    _setup_all(app, key)
    srv.stop()
    assert all(key not in s for s in said)
    assert key not in cfg_path.read_text()
    with open(os.path.join(app.cfg.data_dir, "provider_env.json")) as f:
        assert json.load(f)["OPENROUTER_API_KEY"] == key
    assert oct(os.stat(os.path.join(
        app.cfg.data_dir, "provider_env.json")).st_mode & 0o777) == "0o600"


def test_the_key_is_not_in_the_trace_either(tmp_path):
    app, srv, cfg_path, said = _boot(tmp_path)
    key = "sk-or-v1-tracecheck9876543210"
    logged = []
    app.trace = lambda ev, **kw: logged.append(json.dumps(kw))
    _setup_all(app, key)
    srv.stop()
    assert all(key not in line for line in logged)


def test_the_end_is_a_doctor_report_and_a_real_turn(tmp_path):
    app, srv, cfg_path, said = _boot(tmp_path, {"front": [{"content": "hi"}],
                                                "worker": []})
    key = "sk-or-v1-abcdef0123456789"
    _setup_all(app, key)
    assert "Setup done" in said[-1] and "Self-check" in said[-1]
    assert firstrun.load(str(app.cfg.data_dir))["done"] is True
    # and the next message is served by the model, not by setup
    _ask(app, "hello there", 9)
    srv.stop()
    assert app._setup_mode is False
    assert any(r for r in srv.requests)          # a real turn went through


def test_a_telegram_choice_asks_for_the_bot_token_and_keeps_it_secret(tmp_path):
    app, srv, cfg_path, said = _boot(tmp_path)
    _ask(app, "424242")
    _ask(app, "openrouter")
    _ask(app, "sk-or-v1-abcdef0123456789")
    _ask(app, "telegram")
    assert "@BotFather" in said[-1]
    token = "123456789:AAHfake-token-value-here"
    _ask(app, token, 5)
    srv.stop()
    assert token not in " ".join(said)
    with open(os.path.join(app.cfg.data_dir, "telegram_token")) as f:
        assert f.read().strip() == token
    assert "enabled: true" in cfg_path.read_text()


def test_an_unusable_answer_asks_again_without_writing(tmp_path):
    app, srv, cfg_path, said = _boot(tmp_path)
    _ask(app, "my name is not a number")
    assert "does not look like a Telegram user id" in said[-1]
    assert not cfg_path.exists()
    _ask(app, "mysteryprovider", 2)
    _ask(app, "424242", 3)
    _ask(app, "mysteryprovider", 4)
    srv.stop()
    assert "I can set up" in said[-1]


def test_a_rerun_never_overwrites_an_existing_value(tmp_path):
    app, srv, cfg_path, said = _boot(tmp_path)
    _ask(app, "424242")
    _ask(app, "groq")
    srv.stop()
    first = cfg_path.read_text()
    kept = firstrun.merge_config(str(cfg_path), str(app.cfg.data_dir))
    srv2_app, srv2, _, _ = _boot(tmp_path)
    srv2.stop()
    assert "timezone" in kept and "quiet_start" in kept
    assert cfg_path.read_text() == first      # the re-run changed nothing
