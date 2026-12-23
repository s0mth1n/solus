"""Pass 16: deployment as a posed fact - the prompt carries the
provisioned value, and its absence says 'don't know', never an
inference from the environment."""
from test_core import make_app, run


def test_example_config_provisions_the_phone():
    from stick.config import load
    cfg = load("config.example.yaml")
    assert cfg.deployment == "the owner's phone (Termux)"


def test_prompt_states_the_provisioned_deployment(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    app.cfg.deployment = "altare.gg free container"
    run(app.handle({"text": "hi", "message_id": 2}))
    sysmsg = srv.requests[0]["messages"][0]["content"]
    assert "Where you run: altare.gg free container" in sysmsg
    srv.stop()


def test_prompt_without_provisioning_says_dont_know(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    run(app.handle({"text": "hi", "message_id": 2}))
    sysmsg = srv.requests[0]["messages"][0]["content"]
    assert "don't know where you're running" in sysmsg
    srv.stop()
