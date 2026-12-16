"""A big file arrives as a tap, not as parts and a `cat` command.

The channel cap is 50MB on Telegram and the box's answer used to be 2-8 parts
plus a shell command. Where the app is serving and a public url is configured,
the file is one short-lived link instead: it names that one file, it expires,
and only its hash is stored. Where no link is possible the split is still the
answer.
"""
import asyncio
import os

from solus import filelinks
from solus.appapi import AppAPI
from solus.store import Store
from test_core import make_app

LIMIT = 50 * 1024 * 1024


def run(coro):
    return asyncio.run(coro)


def _file(tmp_path, name="bundle.zip", size=16):
    p = tmp_path / name
    with open(p, "wb") as f:
        f.write(b"z" * size)
    return str(p)


# ---- the token itself ------------------------------------------------------

def test_a_token_resolves_to_its_one_file(tmp_path):
    st = Store(str(tmp_path))
    try:
        path = _file(tmp_path)
        tok = filelinks.mint(st, path, "bundle.zip", now=1000.0)
        got = filelinks.resolve(st, tok, now=1001.0)
    finally:
        st.close()
    assert got == {"path": path, "name": "bundle.zip"}, got


def test_only_the_hash_is_stored(tmp_path):
    st = Store(str(tmp_path))
    try:
        path = _file(tmp_path)
        tok = filelinks.mint(st, path, now=1000.0)
        raw = st.kv_get(filelinks.KEY, "")
    finally:
        st.close()
    assert tok not in raw, "the token itself is in the store"
    assert filelinks._hash(tok) in raw


def test_an_expired_token_is_gone_and_reads_like_an_unknown_one(tmp_path):
    st = Store(str(tmp_path))
    try:
        path = _file(tmp_path)
        tok = filelinks.mint(st, path, ttl=60, now=1000.0)
        assert filelinks.resolve(st, tok, now=1059.0)
        assert filelinks.resolve(st, tok, now=1061.0) is None
        assert filelinks.resolve(st, "not-a-token", now=1001.0) is None
        assert filelinks.resolve(st, "", now=1001.0) is None
    finally:
        st.close()


def test_a_file_that_is_gone_does_not_resolve(tmp_path):
    st = Store(str(tmp_path))
    try:
        path = _file(tmp_path)
        tok = filelinks.mint(st, path, now=1000.0)
        os.remove(path)
        assert filelinks.resolve(st, tok, now=1001.0) is None
    finally:
        st.close()


def test_no_base_url_means_no_link(tmp_path):
    st = Store(str(tmp_path))
    try:
        path = _file(tmp_path)
        assert filelinks.url(st, path, "bundle.zip", "") == ""
        got = filelinks.url(st, path, "bundle.zip", "https://box.example")
        assert got.startswith("https://box.example/d/"), got
    finally:
        st.close()


# ---- the route -------------------------------------------------------------

def test_the_link_serves_the_file_without_the_bearer_token(tmp_path):
    st = Store(str(tmp_path))
    api = AppAPI(st, str(tmp_path), on_message=lambda i: None,
                 token="tok", port=0)
    path = _file(tmp_path, "bundle.zip", 40)

    async def go():
        await api.start()
        try:
            tok = filelinks.mint(st, path, "bundle.zip")
            r, w = await asyncio.open_connection("127.0.0.1", api.port)
            w.write((f"GET /d/{tok} HTTP/1.1\r\nHost: x\r\n"
                     "Content-Length: 0\r\n\r\n").encode())
            await w.drain()
            resp = await r.read()
            w.close()
            head, _, body = resp.partition(b"\r\n\r\n")
            # and an expired one answers like a link that never existed
            bad = await _status(api, "/d/not-a-real-token")
        finally:
            await api.stop()
        return head, body, bad

    head, body, bad = run(go())
    st.close()
    assert head.startswith(b"HTTP/1.1 200"), head
    assert b'bundle.zip' in head, head
    assert body == b"z" * 40, body
    assert bad == 404, bad


async def _status(api, path):
    r, w = await asyncio.open_connection("127.0.0.1", api.port)
    w.write((f"GET {path} HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\n\r\n"
             ).encode())
    await w.drain()
    resp = await r.read()
    w.close()
    return int(resp.split(b" ")[1])


# ---- the delivery path -----------------------------------------------------

def _over_cap(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    out = os.path.join(str(app.cfg.data_dir), "out")
    os.makedirs(out, exist_ok=True)
    p = os.path.join(out, "bundle.zip")
    with open(p, "wb") as f:
        f.truncate(LIMIT + 8 * 1024 * 1024)
    return app, srv, p


def test_a_big_file_arrives_as_a_link_and_no_parts_are_cut(tmp_path):
    app, srv, p = _over_cap(tmp_path)
    app.cfg.public_base_url = "https://box.example"
    app.appapi = object()          # the app is serving
    sent_docs = []
    real = app.tg.send_document

    async def doc(path, *a, **k):
        sent_docs.append(path)
        return await real(path, *a, **k)

    app.tg.send_document = doc
    try:
        run(app._deliver_files([p], None, "bundle"))
        lines = [b for k, b in app.tg.sent if k == "text"]
    finally:
        srv.stop()
    link = [t for t in lines if "https://box.example/d/" in t]
    assert link, lines
    assert "works for an hour" in link[0], link[0]
    assert sent_docs == [], sent_docs          # nothing was cut into parts
    assert not any(".part" in d for d in sent_docs), sent_docs


def test_without_a_public_url_the_split_still_happens(tmp_path):
    app, srv, p = _over_cap(tmp_path)
    app.cfg.public_base_url = ""
    app.appapi = object()
    parts = []
    real = app.tg.send_document

    async def doc(path, *a, **k):
        parts.append(path)
        return await real(path, *a, **k)

    app.tg.send_document = doc
    try:
        run(app._deliver_files([p], None, "bundle"))
        lines = [b for k, b in app.tg.sent if k == "text"]
    finally:
        srv.stop()
    assert parts and all(".part" in x for x in parts), parts
    assert any("in 2 parts" in t for t in lines), lines
