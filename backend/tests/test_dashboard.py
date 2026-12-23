"""Row 110: the read-only page over the app API's own routes.

What this pins: the page is off unless asked for, it is loopback only and
refuses another bind, every figure it draws is what the named route answers
(compared against the route, never a literal), and nothing sent to it can
change state.
"""

import asyncio
import base64
import json
import types
from html.parser import HTMLParser

import pytest

from stick import appapi, usage
from stick.appapi import AppAPI
from stick.config import Provider
from stick.store import Store


@pytest.fixture(autouse=True)
def _provider_keys(monkeypatch):
    """The provider key this file names is set here, not inherited from
    the shell (tests/test_test_env_hygiene.py, 12-19)."""
    monkeypatch.setenv("K", "x")


TOKEN = "tok"


async def raw(api, method, path, headers=None, body=b""):
    """One request; returns status, headers (lowercased) and body."""
    r, w = await asyncio.open_connection("127.0.0.1", api.port)
    h = {"Host": "x", "Content-Length": str(len(body))}
    h.update(headers or {})
    w.write((f"{method} {path} HTTP/1.1\r\n"
             + "".join(f"{k}: {v}\r\n" for k, v in h.items())
             + "\r\n").encode() + body)
    await w.drain()
    resp = await r.read()
    w.close()
    head, _, payload = resp.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    hdrs = {}
    for ln in lines[1:]:
        k, _, v = ln.partition(":")
        hdrs[k.strip().lower()] = v.strip()
    return int(lines[0].split()[1]), hdrs, payload


def bearer(tok=TOKEN):
    return {"Authorization": f"Bearer {tok}"}


def basic(tok=TOKEN):
    return {"Authorization": "Basic "
            + base64.b64encode(f"me:{tok}".encode()).decode()}


async def events(api, since, upto):
    """What GET /v1/events?since= streams, read until seq `upto`."""
    r, w = await asyncio.open_connection("127.0.0.1", api.port)
    w.write((f"GET /v1/events?since={since} HTTP/1.1\r\nHost: x\r\n"
             f"Authorization: Bearer {TOKEN}\r\n\r\n").encode())
    await w.drain()
    buf, got = b"", []
    while not got or got[-1]["seq"] < upto:
        chunk = await asyncio.wait_for(r.read(65536), 5)
        assert chunk, "stream closed early"
        buf += chunk
        while b"\n\n" in buf:
            block, buf = buf.split(b"\n\n", 1)
            for ln in block.decode().split("\n"):
                if ln.startswith("data: "):
                    got.append(json.loads(ln[6:]))
        if upto == 0:
            break
    w.close()
    return got


class Figures(HTMLParser):
    """Every drawn figure: (data-src, data-path, cut, text)."""

    def __init__(self):
        super().__init__()
        self.out, self._cur = [], None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if "data-src" in a:
            self._cur = [a["data-src"], a["data-path"], "data-cut" in a, ""]

    def handle_data(self, data):
        if self._cur is not None:
            self._cur[3] += data

    def handle_endtag(self, tag):
        if self._cur is not None and tag == "span":
            self.out.append(tuple(self._cur))
            self._cur = None


def resolve(obj, path):
    for part in path.split("."):
        if isinstance(obj, list):
            if "=" in part:
                k, _, v = part.partition("=")
                obj = next(x for x in obj if str(x.get(k)) == v)
            else:
                obj = obj[int(part)]
        else:
            obj = obj[part]
    return obj


def shown(v):
    return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)


def seeded(tmp_path, **kw):
    st = Store(str(tmp_path))
    approvals, msgs = [], []
    api = AppAPI(st, str(tmp_path), token=TOKEN, port=0,
                 on_message=lambda item: msgs.append(item),
                 on_approval=lambda i, y: approvals.append((i, y)) or True,
                 on_control=lambda what: {"provider": "p1", "queue": 2,
                                          "uptime_s": 12.5,
                                          "workers": {"busy": 1}},
                 **kw)
    p = Provider(name="p1", base_url="http://x", api_key_env="K", model="m",
                 price_in=2.0, price_out=10.0)
    usage.record(st, p, 1200, 300, task_id=7)
    usage.record(st, p, 50, 5)
    usage.set_budget(st, 3.5, None)
    api.record_user("what is on today?")
    api.emit("tool_call", name="calendar_list", ok=None, call_id="c1")
    api.emit("tool_call", name="calendar_list", ok=True, call_id="c1")
    api.emit("reply", text="two meetings & a <dentist> " + "x" * 600)
    api.emit("tool_call", name="web_fetch", ok=False, call_id="c2")
    api.emit("delta", text="partial")
    return api, st, approvals, msgs


def test_dashboard_off_by_default(tmp_path):
    from stick import config
    import os
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cfg = config.load(os.path.join(here, "config.example.yaml"))
    assert cfg.app_dashboard is False
    # register() is the one place the agent builds the API: with the default
    # config the page is not switched on
    app = types.SimpleNamespace(cfg=cfg, store=Store(str(tmp_path / "a")),
                                handle=lambda item: None)
    cfg.data_dir = str(tmp_path / "a")
    assert appapi.register(app).dashboard is False
    # off means off: no bind check runs, nothing is offered on the route

    async def go():
        api = AppAPI(Store(str(tmp_path)), str(tmp_path), token=TOKEN,
                     port=0, on_message=lambda i: None)
        assert api.dashboard is False
        await api.start()
        s, _, _ = await raw(api, "GET", "/dashboard", bearer())
        assert s == 404
        s, _, _ = await raw(api, "GET", "/dashboard", basic())
        assert s == 401                  # basic auth is not taken anywhere else
        await api.stop()
    asyncio.run(go())
    AppAPI(Store(str(tmp_path / "b")), str(tmp_path / "b"), token=TOKEN,
           on_message=lambda i: None, host="0.0.0.0")


@pytest.mark.parametrize("host", ["0.0.0.0", "", "::", "192.168.1.5",
                                  "10.0.0.2", "box.example.com"])
def test_dashboard_refuses_non_local_bind(tmp_path, host):
    with pytest.raises(ValueError, match="loopback only"):
        AppAPI(Store(str(tmp_path)), str(tmp_path), token=TOKEN,
               on_message=lambda i: None, host=host, dashboard=True)


def test_dashboard_loopback_binds_and_door(tmp_path):
    for i, host in enumerate(("127.0.0.1", "::1", "localhost")):
        d = tmp_path / str(i)
        assert AppAPI(Store(str(d)), str(d), token=TOKEN, host=host,
                      on_message=lambda x: None, dashboard=True).dashboard

    async def go():
        api, *_ = seeded(tmp_path / "s", dashboard=True)
        # a host moved after construction is refused at start, before any
        # socket is opened
        api.host = "0.0.0.0"
        with pytest.raises(ValueError, match="loopback only"):
            await api.start()
        assert api._server is None
        api.host = "127.0.0.1"
        await api.start()
        s, _, _ = await raw(api, "GET", "/dashboard", bearer())
        assert s == 200
        # a request a proxy forwarded is not a loopback caller
        for h in ("X-Forwarded-For", "Forwarded", "X-Real-IP"):
            s, _, b = await raw(api, "GET", "/dashboard",
                                {**bearer(), h: "203.0.113.9"})
            assert s == 403 and b"data-src" not in b, h
        await api.stop()
    asyncio.run(go())


def test_dashboard_figures_match_endpoints(tmp_path):
    async def go():
        api, *_ = seeded(tmp_path, dashboard=True)
        await api.start()
        s, h, page = await raw(api, "GET", "/dashboard", bearer())
        assert s == 200 and h["content-type"].startswith("text/html")
        s2, _, page2 = await raw(api, "GET", "/dashboard", basic())
        assert s2 == 200 and page2 == page
        p = Figures()
        p.feed(page.decode())
        figs = p.out
        srcs = {f[0] for f in figs}
        assert {src.split("?")[0] for src in srcs} == {
            "/v1/health", "/v1/usage", "/v1/history", "/v1/events"}, srcs
        answers = {}
        for src in srcs:
            if src.startswith("/v1/events"):
                since = int(src.split("=")[1])
                answers[src] = await events(api, since, api.last_seq())
            else:
                st, _, b = await raw(api, "GET", src, bearer())
                assert st == 200, src
                answers[src] = json.loads(b)
        for src, path, cut, text in figs:
            want = shown(resolve(answers[src], path))
            if cut:
                assert want.startswith(text) and len(want) > len(text), path
            else:
                assert text == want, (src, path, text, want)
        # the page is not empty: the seeded facts are on it, each drawn from
        # its route (the values themselves were compared above)
        paths = {(s.split("?")[0], q) for s, q, *_ in figs}
        for need in [("/v1/health", "ok"), ("/v1/health", "queue"),
                     ("/v1/usage", "today.cost"), ("/v1/usage", "budget.usd"),
                     ("/v1/usage", "by_provider.0.tokens"),
                     ("/v1/history", "messages.1.text"),
                     ("/v1/history", "last_seq")]:
            assert need in paths, need
        runs = [q for s, q, *_ in figs
                if s.startswith("/v1/events") and q.endswith(".name")]
        assert len(runs) == 3, runs       # the three tool_call events, no delta
        await api.stop()
    asyncio.run(go())


def test_dashboard_cannot_change_state(tmp_path):
    async def go():
        api, st, approvals, msgs = seeded(tmp_path, dashboard=True)
        await api.start()

        def snapshot():
            return (st.db.execute("SELECT COUNT(*) FROM app_history")
                    .fetchone()[0], api.last_seq(), usage.get_budget(st))
        before = snapshot()
        s, h, page = await raw(api, "GET", "/dashboard?id=a1&yes=1&usd=0",
                               bearer())
        assert s == 200
        assert b"<form" not in page.lower() and b"<script" not in page.lower()
        csp = h["content-security-policy"]
        assert "form-action 'none'" in csp and "default-src 'none'" in csp
        for method in ("POST", "PUT", "DELETE", "PATCH"):
            for body in (json.dumps({"id": "a1", "yes": True}).encode(),
                         json.dumps({"text": "hi"}).encode(),
                         json.dumps({"usd": 0}).encode()):
                s, h, b = await raw(api, method, "/dashboard", bearer(), body)
                assert s == 405 and h.get("allow") == "GET", method
        assert snapshot() == before
        assert approvals == [] and msgs == []
        # no token, a wrong token: nothing drawn, and the browser is asked
        # for the same token the API takes
        for hdr in ({}, bearer("nope"), basic("nope")):
            s, h, b = await raw(api, "GET", "/dashboard", hdr)
            assert s == 401 and b"data-src" not in b
            assert h["www-authenticate"].startswith("Basic")
        # basic auth is taken on the page only, never on the JSON routes
        s, _, _ = await raw(api, "GET", "/v1/health", basic())
        assert s == 401
        await api.stop()
    asyncio.run(go())


def test_dashboard_escapes_what_it_draws(tmp_path):
    """Every figure is text the agent did not choose (a tool name, a
    provider name, his messages, whatever the control hook says), so none of
    it may reach the page as markup, in a cell or in an attribute."""
    bad = '"><script>alert(1)</script><img src=x onerror=alert(2)>'

    async def go():
        st = Store(str(tmp_path))
        api = AppAPI(st, str(tmp_path), token=TOKEN, port=0,
                     on_message=lambda item: None, dashboard=True,
                     on_control=lambda what: {"note": bad, bad: 1})
        p = Provider(name=bad, base_url="http://x", api_key_env="K",
                     model="m", price_in=1.0, price_out=1.0)
        usage.record(st, p, 10, 10)
        api.record_user(bad)
        api.emit("reply", text=bad)
        api.emit("tool_call", name=bad, ok=True, call_id="c1")
        await api.start()
        s, _, page = await raw(api, "GET", "/dashboard", bearer())
        await api.stop()
        assert s == 200
        low = page.lower()
        assert b"<script" not in low and b"<img" not in low
        # and the hostile text is still shown, as text, where it belongs
        f = Figures()
        f.feed(page.decode())
        texts = [t for *_, t in f.out]
        assert texts.count(bad) >= 4, texts   # health, history x2, tool name
        assert any(path == bad for _s, path, *_ in f.out)   # a health key
    asyncio.run(go())


def test_dashboard_garbled_basic_auth_is_a_401(tmp_path):
    async def go():
        api, *_ = seeded(tmp_path, dashboard=True)
        await api.start()
        for junk in ("Basic !!!", "Basic =", "Basic "
                     + base64.b64encode(b"\xff\xfe:\xff").decode(),
                     "Basic " + base64.b64encode(b"no-colon").decode()):
            s, _, b = await raw(api, "GET", "/dashboard",
                                {"Authorization": junk})
            assert s == 401 and b"data-src" not in b, junk
        await api.stop()
    asyncio.run(go())
