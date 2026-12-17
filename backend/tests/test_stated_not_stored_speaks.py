"""A value he stated that did not land is said out loud, not only recorded.

The turn already called Store.stated_not_stored after extraction (agent.py
_memory_extract) and wrote an audit row and a trace when something was
missing. /audit lists the last fifteen rows, so it was inspectable on request -
but a dropped fact is exactly the thing he would not know to look for, and a
memory that quietly loses a date is the silence defect in the one place he
trusts most.

The line names a COUNT, never the values: the same rule that keeps a card
number out of the audit row applies to a reply that would put it in his
history a second time.
"""
import asyncio

from test_core import make_app, run


def _drive(tmp_path, said, extractor_reply):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})

    async def extractor(text, one_thought=False):
        return {"content": extractor_reply}
    app._auto_remember_call = extractor
    app.cfg.auto_memory = True
    run(asyncio.wait_for(app._memory_extract(said, 1, False), timeout=25))
    srv.stop()
    return [b for k, b in app.tg.sent if k == "text"]


def test_a_lost_value_is_said_out_loud(tmp_path):
    sent = _drive(tmp_path, "the plumber comes at 6pm sunday", "NOTHING")
    blob = " ".join(sent)
    assert "did not make it into memory" in blob, sent
    # the value itself is not echoed back into a second row
    assert "6pm" not in blob, blob


def test_a_landed_value_says_nothing(tmp_path):
    sent = _drive(tmp_path, "the plumber comes at 6pm sunday",
                  "fact: the plumber comes at 6pm sunday")
    assert not any("did not make it into memory" in b for b in sent), sent
