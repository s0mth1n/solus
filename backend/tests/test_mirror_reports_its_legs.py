"""MirrorTG says which leg took the line, instead of inventing an id.

Live on the box (12-18): the app kept a promise the real channel had refused.
`MirrorTG.send` returned -1 whenever the real id was falsy, on the reasoning
that the app already had the line - and -1 is truthy, so `_went_ok(-1)` read
True and the caller recorded "he was told" about a send Telegram refused. That
is the made-up-id shape `_went_ok`'s own docstring warns about, one layer below
it, and the comment above the old line admits the shape had already bitten: the
boot notice sent five copies to app_outbox this way.

Two facts now, not one number: `last_legs` says what each leg did, and the
return value answers the question it is for - what id a caller edits. A refused
real send is falsy, so a caller can tell. The one case that keeps -1 is a real
transport that reports no ids at all (NullTG, app-only): there the app IS the
front door and a falsy answer would make callers retry a line that did arrive.
"""
import asyncio

from solus import mirror
from solus.telegram import NullTG


class _Real:
    """A real transport that reports ids and refuses every send."""

    has_message_ids = True

    async def send(self, text, reply_to=None, buttons=None):
        return None


class _RealThatWorks(_Real):
    async def send(self, text, reply_to=None, buttons=None):
        return 4242


class _Api:
    def __init__(self, works=True):
        self.works = works
        self.events = []

    def emit(self, type_, **kw):
        if not self.works:
            raise RuntimeError("the app is not there")
        self.events.append((type_, kw.get("text")))
        return 1


def test_a_refused_real_send_is_falsy_and_the_legs_say_so():
    api = _Api()
    tg = mirror.MirrorTG(_Real(), api)
    mid = asyncio.run(tg.send("the answer he waited for"))
    assert not mid, mid
    assert tg.last_legs == {"app": True, "real": False,
                            "reaches": "real"}, tg.last_legs


def test_a_send_both_legs_took_reports_the_id_and_both_legs():
    api = _Api()
    tg = mirror.MirrorTG(_RealThatWorks(), api)
    mid = asyncio.run(tg.send("the answer he waited for"))
    assert mid == 4242, mid
    assert tg.last_legs == {"app": True, "real": True,
                            "reaches": "real"}, tg.last_legs


def test_an_app_only_transport_still_answers_truthy():
    """NullTG reports no ids, so the app is the front door: a falsy answer here
    would make every caller retry a line that did arrive - the five-copies
    shape the old comment names."""
    api = _Api()
    tg = mirror.MirrorTG(NullTG(), api)
    mid = asyncio.run(tg.send("the answer he waited for"))
    assert mid == -1, mid
    assert tg.last_legs == {"app": True, "real": False,
                            "reaches": "app"}, tg.last_legs


def test_an_app_that_is_not_there_is_its_own_leg():
    api = _Api(works=False)
    tg = mirror.MirrorTG(_RealThatWorks(), api)
    mid = asyncio.run(tg.send("the answer he waited for"))
    assert mid == 4242, mid
    assert tg.last_legs == {"app": False, "real": True,
                            "reaches": "real"}, tg.last_legs


def test_an_app_origin_send_reaches_him_through_the_app():
    """He wrote in the app, so the answer stays in the app - and that path
    returns 0 by design, with no transport id to give. On the box (12-18) that
    0 was read as "nothing went out", so a delivered line was treated as
    undelivered and the ack sweep repeated it every 20 to 40 seconds for
    hours."""
    api = _Api()
    tg = mirror.MirrorTG(_Real(), api)
    mid = asyncio.run(tg.send("the answer he waited for", reply_to=-7))
    assert mid == 0, mid
    assert tg.last_legs == {"app": True, "real": False,
                            "reaches": "app"}, tg.last_legs
