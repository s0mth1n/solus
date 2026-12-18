"""Row 17's remaining half: every number or date he states either lands in a
row or is logged as dropped.

The row's gap column: "Add a post-turn check that every owner-stated
number/date landed in a row or is logged as dropped". The live failure behind
it is 'mom's flight lands 6pm sunday' going missing and nothing in the run
saying so - the extraction returned NOTHING, the self-fallback did not fire,
and the sentence was simply gone.

The check is a ledger, not a second extractor: after the memory step, each
time, date and amount in his message is looked for in the rows written for
that message, and anything absent is traced as fact_dropped with its value.
"""

import asyncio

from test_core import make_app, run


def _traces(app):
    out = []
    real = app.trace

    def spy(event, **fields):
        out.append((event, fields))
        return real(event, **fields)
    app.trace = spy
    return out


def _drive(tmp_path, said, extractor_reply):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})

    async def extractor(text, one_thought=False):
        return {"content": extractor_reply}
    app._auto_remember_call = extractor
    app.cfg.auto_memory = True
    seen = _traces(app)
    run(asyncio.wait_for(app._auto_remember(said, 1), timeout=20))
    srv.stop()
    return [f for e, f in seen if e == "fact_dropped"], seen


def test_a_dropped_time_is_logged(tmp_path):
    # THE SENTENCE THIS USED IS NOW STORED (12-19): "the plumber comes at
    # 6pm sunday" is exactly the shape the third-party floor was added for -
    # a when and a thing, in his evening - so it no longer drops and this
    # ledger has nothing to report. A hypothetical still drops, which is what
    # the ledger is for.
    drops, seen = _drive(tmp_path,
                         "if the plumber comes at 6pm sunday i'll pay him",
                         "NOTHING")
    assert drops, [e for e, _ in seen]
    assert "6pm" in str(drops[0]).lower(), drops


def test_a_landed_fact_is_not_logged_as_dropped(tmp_path):
    drops, seen = _drive(tmp_path, "the plumber comes at 6pm sunday",
                         "fact: the plumber comes at 6pm sunday")
    assert not drops, drops
    assert any(e == "auto_remember" for e, _ in seen), [e for e, _ in seen]


def test_a_message_with_nothing_to_lose_logs_nothing(tmp_path):
    drops, _seen = _drive(tmp_path, "thanks, that helps", "NOTHING")
    assert drops == [], drops
