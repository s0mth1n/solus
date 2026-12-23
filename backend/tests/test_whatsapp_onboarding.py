"""WhatsApp onboarding in chat (row 105, ported from Hermes).

The Meta fields are asked one per message and checked before they are kept.
The checks are the peer's: a phone number is not a Phone Number ID, a Meta
access token starts with EAA, the app secret is 32 hex characters, and the
allowlist loses its '+', spaces and dashes. Source read: NousResearch/
hermes-agent, plugins/platforms/whatsapp_cloud/setup_wizard.py at f19ebcf4.

What is asserted here is the bite, not the wording: each wrong shape is
refused and nothing is written, and the right one moves the setup on.
"""
import json
import os

from tests.test_fixes import make_app, run
from stick import firstrun, waonboard

GOOD_ID = "7794189252778687"
GOOD_TOKEN = "EAA" + "b" * 120
GOOD_SECRET = "a" * 32


def _boot(tmp_path):
    app, srv = make_app(tmp_path, [])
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
    return firstrun.load(app.cfg.data_dir)


def _to_whatsapp(app):
    _ask(app, "424242", 1)
    _ask(app, "openrouter", 2)
    _ask(app, "sk-or-v1-abcdef0123456789", 3)
    return _ask(app, "whatsapp", 4)


def test_the_phone_number_is_refused_where_the_id_is_asked_for(tmp_path):
    app, srv, cfg_path, said = _boot(tmp_path)
    try:
        st = _to_whatsapp(app)
        assert st["channel"] == "whatsapp"
        st = _ask(app, "+91 90000 00001", 5)
        assert not st.get("wa_phone_number_id"), st
        assert "numeric" in said[-1], said[-1]
        st = _ask(app, "919000000001", 6)
        assert not st.get("wa_phone_number_id"), st
        assert "phone number itself" in said[-1], said[-1]
        st = _ask(app, GOOD_ID, 7)
        assert st["wa_phone_number_id"] == GOOD_ID
    finally:
        srv.stop()


def test_a_foreign_token_is_named_rather_than_stored(tmp_path):
    app, srv, cfg_path, said = _boot(tmp_path)
    try:
        _to_whatsapp(app)
        _ask(app, GOOD_ID, 5)
        st = _ask(app, "sk-or-v1-abcdef0123456789", 6)
        assert not st.get("wa_access_token"), st
        assert "OpenAI key" in said[-1], said[-1]
        st = _ask(app, "EAAtooShort", 7)
        assert not st.get("wa_access_token"), st
        st = _ask(app, GOOD_TOKEN, 8)
        assert st["wa_access_token"] == GOOD_TOKEN
    finally:
        srv.stop()


def test_the_app_secret_must_be_thirty_two_hex_characters(tmp_path):
    app, srv, cfg_path, said = _boot(tmp_path)
    try:
        _to_whatsapp(app)
        _ask(app, GOOD_ID, 5)
        _ask(app, GOOD_TOKEN, 6)
        st = _ask(app, "z" * 32, 7)
        assert not st.get("wa_app_secret"), st
        assert "hex" in said[-1], said[-1]
        st = _ask(app, "a" * 31, 8)
        assert not st.get("wa_app_secret"), st
        st = _ask(app, GOOD_SECRET, 9)
        assert st["wa_app_secret"] == GOOD_SECRET
    finally:
        srv.stop()


def test_the_numbers_lose_their_plus_and_the_channel_turns_on(tmp_path):
    app, srv, cfg_path, said = _boot(tmp_path)
    try:
        _to_whatsapp(app)
        _ask(app, GOOD_ID, 5)
        _ask(app, GOOD_TOKEN, 6)
        _ask(app, GOOD_SECRET, 7)
        st = _ask(app, "+91 90000-00001, +1 55501099999", 8)
        assert st["wa_numbers"] == "919000000001,155501099999", st
        assert st["wa_done"] is True
        # the verify token is generated, shown once, and stored
        tok = st["wa_verify_token"]
        assert len(tok) >= 32
        assert tok in said[-1]
        # the credentials went to the messaging store, not to config.yaml
        cfg = open(cfg_path).read()
        assert GOOD_TOKEN not in cfg and GOOD_SECRET not in cfg, cfg
        assert "enabled: true" in cfg
        assert "919000000001" in cfg
        from stick.messaging import Messaging
        saved = Messaging(app.cfg.data_dir).values("whatsapp")
        assert saved["access_token"] == GOOD_TOKEN
        assert saved["app_secret"] == GOOD_SECRET
        assert saved["phone_number_id"] == GOOD_ID
        assert saved["allowed_numbers"] == "919000000001,155501099999"
        assert saved["verify_token"] == tok
    finally:
        srv.stop()


def test_a_bad_number_leaves_the_channel_off(tmp_path):
    app, srv, cfg_path, said = _boot(tmp_path)
    try:
        _to_whatsapp(app)
        _ask(app, GOOD_ID, 5)
        _ask(app, GOOD_TOKEN, 6)
        _ask(app, GOOD_SECRET, 7)
        st = _ask(app, " , - , ", 8)
        assert not st.get("wa_done"), st
        assert not st.get("wa_numbers"), st
        assert "at least one number" in said[-1], said[-1]
    finally:
        srv.stop()


def test_the_checks_are_the_peers_shape_not_ours(tmp_path):
    """The bite, without the app: each validator refuses exactly the shapes
    the peer refuses, and accepts what it accepts."""
    assert waonboard.validate_phone_number_id(GOOD_ID)[0]
    assert not waonboard.validate_phone_number_id("919000000001")[0]
    assert not waonboard.validate_phone_number_id("+917794189252778687")[0]
    assert waonboard.validate_access_token(GOOD_TOKEN)[0]
    assert not waonboard.validate_access_token("sk-" + "x" * 120)[0]
    assert not waonboard.validate_access_token("EAA" + "b" * 10)[0]
    assert waonboard.validate_app_secret(GOOD_SECRET)[0]
    # the peer lowercases before matching, so upper-case hex is accepted too
    assert waonboard.validate_app_secret("A" * 32)[0]
    assert not waonboard.validate_app_secret("g" * 32)[0]
    assert not waonboard.validate_app_secret("a" * 33)[0]
    assert waonboard.normalise_numbers("+91 90000-00001") == "919000000001"
