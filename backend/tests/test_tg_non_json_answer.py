"""A Bot API answer that is not JSON is a failed call, said as one.

When Telegram's front end is overloaded it answers 502 Bad Gateway with an
HTML page, not the usual {"ok": false, ...} body. _post called r.json() on it
and the decoder's error escaped as a JSONDecodeError: poll() only swallows
transport and API errors, so a passing 502 was counted as a poller DEATH and
he was told "The Telegram poller stopped (Expecting value: line 1 column 1
(char 0))" - a parser's words, about a hiccup every other 5xx rides out with
a quiet backoff (12-19).

Driven through httpx.MockTransport, so the real _post parses the real body.
"""
import asyncio

import httpx

from stick import telegram
from stick.telegram import Telegram

HTML_502 = (b"<html><head><title>502 Bad Gateway</title></head><body>"
            b"<center><h1>502 Bad Gateway</h1></center><hr>"
            b"<center>nginx</center></body></html>")


def _tg(handler):
    tg = Telegram("tok", [42], None)
    tg._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return tg


def _gateway(request):
    return httpx.Response(502, content=HTML_502,
                          headers={"content-type": "text/html"})


def test_a_502_page_is_a_failed_call_that_names_the_status():
    tg = _tg(_gateway)

    async def go():
        try:
            await tg._post("getMe")
        except RuntimeError as e:
            return str(e)
        finally:
            await tg.close()
        return None

    err = asyncio.run(go())
    assert err is not None, "a 502 page must be a failure, not a result"
    assert "502" in err, err
    assert "Expecting value" not in err, err
    # the send path's doubt rule still reads it as possibly landed: a 502
    # after the request went in proves nothing either way
    assert telegram.may_have_landed(err)


def test_a_502_page_on_the_long_poll_is_a_backoff_not_a_death(monkeypatch):
    tg = _tg(_gateway)
    slept = []

    async def nap(s):
        slept.append(s)

    monkeypatch.setattr(telegram.asyncio, "sleep", nap)

    async def go():
        try:
            return await tg.poll()
        finally:
            await tg.close()

    # a death would raise out of poll() into the supervisor
    assert asyncio.run(go()) == []
    assert tg._fails == 1 and slept, (tg._fails, slept)


def test_a_json_error_answer_is_still_read_as_before():
    def refused(request):
        return httpx.Response(400, json={
            "ok": False, "error_code": 400,
            "description": "Bad Request: can't parse entities"})
    tg = _tg(refused)

    async def go():
        try:
            await tg._post("sendMessage", json={"chat_id": 1, "text": "x"})
        except RuntimeError as e:
            return str(e)
        finally:
            await tg.close()

    err = asyncio.run(go())
    assert "can't parse entities" in err, err
