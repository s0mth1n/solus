"""The composed sentence has to agree and keep his own words.

"the keys to the flat are on friday" used to be stored as "the keys to the
flat is on Friday", and "my sister's flight" as "the sister's flight": the
number was read off the last word and the determiner was invented.
"""
import asyncio
import re

from test_core import make_app, run


def _app(tmp_path, front):
    return make_app(tmp_path, {"front": front,
                               "memory": [{"content": "NOTHING"}] * 8,
                               "quick": [{"content": "ok"}] * 6})


def _send(app, text, mid):
    async def go():
        await app.handle({"text": text, "message_id": mid, "chat_id": 555})
        await asyncio.sleep(0.2)

    run(go())


def _facts(app):
    return [r[0] for r in app.store.db.execute(
        "SELECT text FROM memory ORDER BY id")]


def test_a_plural_head_takes_are(tmp_path, monkeypatch):
    app, srv = _app(tmp_path, [{"content": "MODEL ANSWER"}] * 20)
    _send(app, "the keys to the flat are on friday", 1)
    facts = _facts(app)
    assert facts, "nothing was stored"
    line = [f for f in facts if "keys" in f][0]
    assert " keys to the flat are on " in line, line
    srv.stop()


def test_a_singular_head_takes_is_even_with_a_plural_tail(tmp_path,
                                                          monkeypatch):
    app, srv = _app(tmp_path, [{"content": "MODEL ANSWER"}] * 20)
    _send(app, "the rent for the flats is on friday", 1)
    facts = _facts(app)
    assert facts, "nothing was stored"
    line = [f for f in facts if "rent" in f][0]
    assert " rent for the flats is on " in line, line
    srv.stop()


def test_his_own_possessive_is_kept(tmp_path, monkeypatch):
    app, srv = _app(tmp_path, [{"content": "MODEL ANSWER"}] * 20)
    _send(app, "my sister's flight is on friday", 1)
    facts = _facts(app)
    assert facts, "nothing was stored"
    line = [f for f in facts if "flight" in f][0]
    assert line.startswith("my sister's flight"), line
    assert "the sister's" not in line, line
    srv.stop()


def test_a_prepositional_phrase_keeps_the_article_it_had(tmp_path,
                                                         monkeypatch):
    app, srv = _app(tmp_path, [{"content": "MODEL ANSWER"}] * 20)
    _send(app, "the meeting about the lease is on friday", 1)
    facts = _facts(app)
    assert facts, "nothing was stored"
    line = [f for f in facts if "meeting" in f][0]
    assert re.match(r"^the meeting about the lease is on \w+day ", line), line
    srv.stop()


def test_the_determiner_he_used_is_kept(tmp_path, monkeypatch):
    app, srv = _app(tmp_path, [{"content": "MODEL ANSWER"}] * 20)
    cases = [("the landlord's email is on friday", "the landlord's email is on"),
             ("his sister's flight is on friday", "his sister's flight is on"),
             ("her dentist appointment is on monday",
              "her dentist appointment is on"),
             ("no, his flight is to Delhi on friday",
              "his flight to Delhi is on")]
    for i, (text, want) in enumerate(cases, 1):
        _send(app, text, i)
        facts = _facts(app)
        assert any(f.startswith(want) for f in facts), (text, want, facts)
    srv.stop()
