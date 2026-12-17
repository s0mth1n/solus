"""A connection that was never made is not a send in doubt.

Measured on main 12-17: a box with no network recorded every failed send as
"it may have landed", so it queued nothing and retried nothing - silence, and
the worse of the two trades, because a duplicate is at least a duplicate of
something he wanted.

The line is whether the failure can prove the request never left: no
connection, no DNS answer, no TLS handshake, no route. A read timeout after
the request was accepted proves nothing and stays in doubt.
"""
import asyncio

import httpx
import pytest

from test_core import make_app, run
from solus import telegram as T


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tg = T.Telegram(token="t", allowed_users=[1], store=app.store)
    return app, srv, tg


def _fail_with(tg, exc):
    async def post(method, **kw):
        raise exc
    tg._post = post


def _states(app):
    return [dict(r) for r in app.store.delivery_rows(None, limit=20)]


def test_a_network_that_is_down_is_queued_not_called_unconfirmed(tmp_path):
    app, srv, tg = _app(tmp_path)
    try:
        _fail_with(tg, RuntimeError("network down"))
        run(tg.send("the answer he waited for"))
        assert len(tg._outbox) == 1, tg._outbox
        assert not [r for r in _states(app) if r["state"] == "unconfirmed"], \
            _states(app)
    finally:
        srv.stop()


def test_a_read_timeout_after_the_request_stays_in_doubt(tmp_path):
    """The other half of the line: this one may have landed."""
    app, srv, tg = _app(tmp_path)
    try:
        _fail_with(tg, RuntimeError("ReadTimeout: read timed out"))
        run(tg.send("words that may already be there"))
        assert tg._outbox == [], tg._outbox
        assert [r for r in _states(app) if r["state"] == "unconfirmed"], \
            _states(app)
    finally:
        srv.stop()


def test_the_client_saying_nothing_was_written_outranks_the_wording(tmp_path):
    """An httpx connect failure whose message says nothing recognisable."""
    app, srv, tg = _app(tmp_path)
    try:
        async def boom(url, **kw):
            # a proxy that never opened a tunnel: nothing was written, and
            # the message itself says nothing a string rule would know
            raise httpx.ProxyError("tunnel failed")
        tg._client.post = boom
        run(tg.send("the answer he waited for"))
        assert len(tg._outbox) == 1, tg._outbox
        assert not [r for r in _states(app) if r["state"] == "unconfirmed"], \
            _states(app)
    finally:
        srv.stop()


def test_a_refused_connection_is_queued(tmp_path):
    app, srv, tg = _app(tmp_path)
    try:
        _fail_with(tg, RuntimeError("ConnectError: connection refused"))
        run(tg.send("the answer he waited for"))
        assert len(tg._outbox) == 1, tg._outbox
    finally:
        srv.stop()
