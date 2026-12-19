"""COMPARISON row 17: a durable fact he states in chat is kept, and recalled.

The row's proof is "the message 'mom's flight lands 6pm sunday' is remembered
and recalled; a chat test". Two shapes lost that sentence on main 973f876a:

- THE FLOOR WAS ALL OR NOTHING. The dated-plan fallback only ran when the
  extractor answered NOTHING for the whole message, so a message that carried
  a second fact ("mom's flight lands 6pm sunday. my sister is called Meera")
  kept the sister and dropped the flight: stored_any was already true, the
  fallback never ran, and the loss left only a fact_dropped trace.
- THE COMPOSER READ A CLOCK AS A SUBJECT. "my flight lands at 9:40pm on
  friday" composed "my 40pm is on Friday 25 Dec 2026 at 9:40pm" - the subject
  group could not hold a colon, so the match began inside the clock and the
  word "flight" left the row entirely, which is also why recall could not
  find it.

Both are driven through app.handle, the turn rather than the function: the
defect is the fact missing from memory after a real message, not a helper
returning the wrong bool.
"""
import asyncio

from test_core import make_app

K2 = "mom's flight lands 6pm sunday. my sister is called Meera"


def _app(tmp_path, memory_answer):
    # auto_memory is the product default (config.py); the test fixture turns
    # it off, and the turn is what this file is about
    app, srv = make_app(tmp_path, {
        "front": [{"content": "ok"}] * 8,
        "memory": [{"content": memory_answer}] * 8,
        "quick": [{"content": "ok"}] * 8,
    })
    app.cfg.auto_memory = True
    return app, srv


def _rows(app):
    return [r["text"] for r in app.store.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL"
        " ORDER BY id").fetchall()]


def _turn(app, text, msg_id):
    async def drive():
        await asyncio.wait_for(
            app.handle({"text": text, "message_id": msg_id}), 30)
        task = getattr(app, "_memory_task", None)
        if task is not None and not task.done():
            await asyncio.wait_for(asyncio.shield(task), 30)
    asyncio.run(drive())


def test_the_flight_stated_beside_another_fact_is_stored_and_recalled(
        tmp_path):
    app, srv = _app(tmp_path, "fact: my sister is called Meera")
    _turn(app, K2, 7)
    rows = _rows(app)
    assert any("6pm" in r and "sunday" in r.lower() for r in rows), rows
    # a later question carries the row into the model's prompt
    _turn(app, "when does mom's flight land?", 8)
    srv.stop()
    prompts = [" ".join(str(m.get("content") or "")
                        for m in (b.get("messages") or []))
               for b in srv.requests]
    assert any("6pm" in p for p in prompts), "the flight never reached a prompt"


def test_a_clock_with_a_colon_keeps_the_subject_he_stated(tmp_path):
    app, srv = _app(tmp_path, "NOTHING")
    _turn(app, "my flight lands at 9:40pm on friday", 7)
    rows = _rows(app)
    srv.stop()
    assert rows, "nothing was stored"
    assert any("flight" in r.lower() and "9:40pm" in r.lower()
               for r in rows), rows
    assert not any("40pm is" in r for r in rows), rows
    assert app.store.recall("when does my flight land"), rows


def test_ordinary_chatter_is_still_not_stored(tmp_path):
    for text in ("lol nice one", "that movie was good",
                 "i'm thinking of buying a bike", "this traffic is awful",
                 "the weather is nice today", "haha ok"):
        app, srv = _app(tmp_path, "NOTHING")
        asyncio.run(app._auto_remember(text, 1))
        srv.stop()
        assert _rows(app) == [], (text, _rows(app))
