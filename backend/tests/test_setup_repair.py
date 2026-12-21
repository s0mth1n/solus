"""Repair mode: /setup reopens the questions without losing an answer he keeps.

Board row 105's gap, closed (main 12-17). Setup could only run on a box with no
config, so changing the provider, the key, the timezone or the quiet hours
later meant editing the config by hand. firstrun.merge_config promised "a
re-run keeps what is already there" in its docstring and had no production
caller - a promise in a comment, which is why nobody noticed the gap.

Three properties, each its own test: it is owner-only, it shows what is set
before it asks anything, and it never shows a secret.
"""
import pytest

from tests.test_fixes import make_app, run
from solus import firstrun

OWNER = 424242
KEY = "sk-or-v1-abcdef0123456789"


def _boot(tmp_path, owner=OWNER):
    app, srv = make_app(tmp_path, [])
    app._setup_mode = True
    cfg_path = tmp_path / "config.yaml"
    app.cfg._loaded_from = str(cfg_path)
    app.tg.owner_id = owner
    said = []

    async def say(text, reply_to=None, **kw):
        said.append(text)
        return True
    app._say = say
    return app, srv, cfg_path, said


def _ask(app, text, mid=1, frm=OWNER):
    run(app.handle({"text": text, "message_id": mid, "from_id": frm}))


def _entry(app, mid=20, frm=OWNER):
    """The bare /setup entry, on the kept handler.

    F (12-21) took /setup off the chat path; the plain words for setup reopen
    ONE item ("change my key"), where this entry shows the status line and
    walks every question, which is the subject of these tests. The answers
    that follow still go through handle, because they are firstrun's turn.
    """
    run(app._command("/setup", {"message_id": mid, "from_id": frm}))


def _set_up(app, key=KEY):
    for i, (text, _m) in enumerate((("424242", 1), ("openrouter", 2),
                                    (key, 3), ("app", 4), ("Tester", 5),
                                    ("Asia/Kolkata", 6), ("22-6", 7),
                                    ("smart", 8)), start=1):
        _ask(app, text, i)


def test_a_non_owner_cannot_reopen_setup(tmp_path):
    """IT CHANGES THE PROVIDER, THE KEY AND THE CHANNEL (main 12-17). A
    command anyone in a group could type would be a privilege escalation, so
    the gate is the same one the approval cards use: the transport's owner id.
    """
    app, srv, cfg_path, said = _boot(tmp_path)
    try:
        _set_up(app)
        before = cfg_path.read_text()
        said.clear()
        _entry(app, 20, frm=777)
        assert said and "Only my owner" in said[-1], said
        st = firstrun.load(app.cfg.data_dir)
        assert not st.get("repair"), st
        assert cfg_path.read_text() == before
    finally:
        srv.stop()


def test_a_repair_keeps_an_unchanged_answer_and_changes_only_what_he_changes(
        tmp_path):
    app, srv, cfg_path, said = _boot(tmp_path)
    try:
        _set_up(app)
        first = cfg_path.read_text()
        said.clear()
        _entry(app, 20)
        # the status line comes first, and it says what is set
        assert said[0].startswith("Setup: "), said
        assert "key set" in said[0], said[0]
        _ask(app, "ok", 21)                 # name: keep
        _ask(app, "Asia/Calcutta", 22)      # timezone: change
        _ask(app, "ok", 23)                 # quiet: keep
        _ask(app, "ok", 24)                 # approval: keep
        _ask(app, "ok", 25)                 # provider: keep
        after = cfg_path.read_text()
        # ONLY THE TIMEZONE LINE MOVED: everything else is byte-identical,
        # including the sections setup never writes (telegram, services,
        # paths), which a whole-file rewrite would drop.
        expect = first.replace("timezone: Asia/Kolkata", "timezone: Asia/Calcutta")
        assert expect != first
        assert after == expect, after
        assert "Setup updated: timezone" in said[-1], said[-1]
    finally:
        srv.stop()


def test_a_repair_never_shows_the_key(tmp_path):
    app, srv, cfg_path, said = _boot(tmp_path)
    try:
        _set_up(app)
        said.clear()
        _entry(app, 20)
        for i, answer in enumerate(("ok", "ok", "ok", "ok", "ok"), start=21):
            _ask(app, answer, i)
        joined = " ".join(said)
        assert KEY not in joined, joined
        assert "key set" in joined, joined
        # and the file never held it either
        assert KEY not in cfg_path.read_text()
    finally:
        srv.stop()


def test_changing_the_provider_asks_for_its_key_again(tmp_path):
    """A provider without its key is a broken box, so the key is part of the
    change rather than something he has to notice he needs."""
    app, srv, cfg_path, said = _boot(tmp_path)
    try:
        _set_up(app)
        said.clear()
        _entry(app, 20)
        for i in (21, 22, 23, 24):
            _ask(app, "ok", i)              # name, timezone, quiet, approval
        _ask(app, "groq", 25)               # provider: change
        assert "API key" in said[-1], said[-1]
        _ask(app, "gsk_0123456789abcdefghij", 26)
        text = cfg_path.read_text()
        assert "  - name: groq" in text, text
        assert "api_key_env: GROQ_API_KEY" in text, text
        assert "openrouter" not in text, text
        assert "gsk_0123456789abcdefghij" not in text
        assert "Setup updated: provider, key" in said[-1], said[-1]
        from solus import providerenv
        store = providerenv.ProviderEnv(app.cfg.data_dir)._load()
        assert store.get("GROQ_API_KEY") == "gsk_0123456789abcdefghij", store
    finally:
        srv.stop()
