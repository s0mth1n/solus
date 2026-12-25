"""A generated or changed password comes back as a one-time copy link
(issue 100, piece 2).

What this file proves:

  * the generate tool's result names the item and says a link was sent, and
    never carries the value; neither does anything said in the chat;
  * the owner's /r/ link shows the value once, on a POST, and is dead on a
    second open and after its TTL; a GET (a chat app's link preview) does not
    spend it;
  * the value is in the vault under the item, so a fill on its site uses it;
  * a change replaces the value: the old one is gone from the store, the rev
    moves on, and a link minted before the change shows nothing;
  * with no public link on the box nothing is generated at all.
"""
import asyncio
import html
import json
import os
import re

import pytest

from stick import consent, secrets

PUBLIC = "https://stick.test"


@pytest.fixture(autouse=True)
def _store(tmp_path):
    secrets.configure(str(tmp_path))
    consent.configure(str(tmp_path), PUBLIC, 900)
    yield
    consent.configure("", "", 900)
    secrets.configure(str(tmp_path / "none"))


def _app(tmp_path, base=PUBLIC):
    from test_core import make_app
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.cfg.public_base_url = base
    secrets.configure(app.cfg.data_dir)
    consent.configure(app.cfg.data_dir, base, 900)
    return app, srv


def _token(sent, prefix=PUBLIC + "/r/"):
    for _k, body in sent:
        if prefix in body:
            return body.split(prefix)[1].split()[0]
    raise AssertionError(f"no {prefix} link in {sent!r}")


def _shown(page: bytes) -> str:
    m = re.search(rb"<pre>(.*?)</pre>", page, re.S)
    return html.unescape(m.group(1).decode()) if m else ""


def _value(name: str) -> str:
    # what a fill on the item's own site gets: the exact-origin resolver
    # every browser fill path goes through
    host = secrets.listing()
    host = [e for e in host if e["name"] == name][0]["hosts"][0]
    return secrets.resolve_origin(name, "https://" + host)


def test_a_generated_password_is_never_in_the_tool_result_and_is_shown_once(
        tmp_path):
    from test_appapi import make, req
    from test_core import run
    from stick import tools as T
    app, srv = _app(tmp_path)
    ctx = T.ToolContext(app.cfg, app.store)

    async def go():
        out = await T.run_tool("generate_password",
                               {"name": "SHOP_PW",
                                "hosts": ["shop.example"]}, ctx, app)
        value = _value("SHOP_PW")
        assert len(value) >= 24
        # the result names the item, says the link went, and carries no value
        assert "SHOP_PW" in out and "link" in out and "sent" in out, out
        assert "{{secret:SHOP_PW}}" in out
        assert value not in out
        # run_tool masks a registered literal on the way out, so a handler
        # that put the value in would show here as a mask: the handler's own
        # result has to be free of it, not just the masked copy
        assert "[redacted]" not in out and "[secret]" not in out, out
        assert not out.startswith("error")
        # nothing said in the chat carries it either
        for _k, body in app.tg.sent:
            assert value not in body
        token = _token(app.tg.sent)

        api, _ = make(tmp_path / "api")
        await api.start()
        try:
            # the page is answered on the link's own token, no bearer token
            s, page = await req(api, "POST", f"/r/{token}", token=None,
                                raw_body=b"show=1", headers={
                                    "Content-Type":
                                        "application/x-www-form-urlencoded"})
            assert s == 200
            assert _shown(page) == value          # shown, once
            assert b"SHOP_PW" in page
            # a second open shows nothing, by POST or by GET
            s2, page2 = await req(api, "POST", f"/r/{token}", token=None,
                                  raw_body=b"show=1")
            assert value.encode() not in page2
            assert html.escape(value).encode() not in page2
            assert _shown(page2) == ""
            s3, page3 = await req(api, "GET", f"/r/{token}", token=None)
            assert value.encode() not in page3
            assert html.escape(value).encode() not in page3
        finally:
            await api.stop()
        # and the ledger and gate rows never held it
        assert value not in json.dumps(consent.recent(50))
        with open(os.path.join(app.cfg.data_dir, "consent.db"), "rb") as fh:
            assert value.encode() not in fh.read()
        # the vault still has it under the item, so the site's fill uses it
        assert secrets.resolve_origin("SHOP_PW", "https://shop.example") \
            == value

    run(go())
    srv.stop()


def test_a_get_does_not_spend_the_reveal_link(tmp_path):
    from test_appapi import make, req
    from test_core import run
    meta = secrets.generate("MAIL_PW", ["mail.example"])
    g = consent.open_reveal("MAIL_PW", meta["rev"])
    value = _value("MAIL_PW")

    async def go():
        api, _ = make(tmp_path)
        await api.start()
        try:
            for _ in range(3):           # a link preview, then him, then again
                s, page = await req(api, "GET", f"/r/{g['token']}",
                                    token=None)
                assert s == 200
                assert b"Show the password" in page
                assert value.encode() not in page
                assert html.escape(value).encode() not in page
            assert consent.state(g["id"]) == "open"
            s, page = await req(api, "POST", f"/r/{g['token']}", token=None,
                                raw_body=b"show=1")
            assert _shown(page) == value
        finally:
            await api.stop()

    run(go())
    assert consent.state(g["id"]) == "used"


def test_the_reveal_link_is_dead_after_its_ttl():
    meta = secrets.generate("TV_PW", ["tv.example"])
    g = consent.open_reveal("TV_PW", meta["rev"], ttl=60)
    consent.sweep(now=g["expires_at"] + 1)
    r = consent.reveal(g["token"])
    assert r["outcome"] == "expired"
    assert "value" not in r
    assert consent.state(g["id"]) == "expired"


def test_the_reveal_link_is_dead_after_its_ttl_without_a_sweep(monkeypatch):
    meta = secrets.generate("TV2_PW", ["tv.example"])
    g = consent.open_reveal("TV2_PW", meta["rev"], ttl=60)
    real = consent.time.time
    monkeypatch.setattr(consent.time, "time", lambda: real() + 3600)
    r = consent.reveal(g["token"])
    assert r["outcome"] == "expired" and "value" not in r


def test_a_change_replaces_the_value_and_a_stale_link_shows_nothing():
    first = secrets.generate("BANK_PW", ["bank.example"])
    old_value = _value("BANK_PW")
    stale = consent.open_reveal("BANK_PW", first["rev"])
    assert first["changed"] is False and "value" not in first

    second = secrets.generate("BANK_PW")              # a change: no hosts
    assert second["changed"] is True
    assert second["rev"] == first["rev"] + 1
    assert second["hosts"] == ["bank.example"]        # kept from the item
    assert "value" not in second
    new_value = _value("BANK_PW")
    assert new_value != old_value
    # the old value is gone from the store, not kept beside the new one
    assert old_value not in json.dumps(secrets._read())
    assert secrets.resolve_origin("BANK_PW", "https://bank.example") \
        == new_value

    # a link made before the change shows nothing, and is spent
    r = consent.reveal(stale["token"])
    assert r["outcome"] == "stale" and "value" not in r
    assert consent.reveal(stale["token"])["outcome"] == "already_answered"

    fresh = consent.open_reveal("BANK_PW", second["rev"])
    r = consent.reveal(fresh["token"])
    assert r["outcome"] == "shown" and r["value"] == new_value


def test_a_change_through_the_tool_says_the_old_value_is_gone(tmp_path):
    from test_core import run
    from stick import tools as T
    app, srv = _app(tmp_path)
    ctx = T.ToolContext(app.cfg, app.store)
    secrets.save("SITE_PW", "typed-by-him-1234", ["site.example"])

    async def go():
        out = await T.run_tool("generate_password", {"name": "SITE_PW"},
                               ctx, app)
        assert "changed" in out and "old value is gone" in out, out
        new = _value("SITE_PW")
        assert new != "typed-by-him-1234" and new not in out
        assert "typed-by-him-1234" not in json.dumps(secrets._read())
        token = _token(app.tg.sent)
        r = consent.reveal(token)
        assert r["outcome"] == "shown" and r["value"] == new

    run(go())
    srv.stop()


def test_no_public_link_refuses_and_generates_nothing(tmp_path):
    from test_core import run
    from stick import tools as T
    app, srv = _app(tmp_path, base="")
    ctx = T.ToolContext(app.cfg, app.store)
    before = secrets.names()

    async def go():
        out = await T.run_tool("generate_password",
                               {"name": "NEW_PW", "hosts": ["new.example"]},
                               ctx, app)
        assert out.startswith("error:") and "public_base_url" in out, out
        assert "nothing was generated" in out
        assert secrets.names() == before
        assert not any("/r/" in b for _k, b in app.tg.sent)

    run(go())
    srv.stop()


def test_a_new_item_needs_hosts_and_the_password_is_strong():
    with pytest.raises(secrets.SecretError):
        secrets.generate("NOHOST_PW")
    assert "NOHOST_PW" not in secrets.names()
    seen = set()
    for i in range(20):
        secrets.generate(f"P{i}", ["x.example"], length=16)
        v = _value(f"P{i}")
        assert len(v) == 16
        assert re.search(r"[a-z]", v) and re.search(r"[A-Z]", v)
        assert re.search(r"[0-9]", v) and re.search(r"[^A-Za-z0-9]", v)
        seen.add(v)
    assert len(seen) == 20


def test_the_agent_cannot_open_a_reveal_page_and_approve_cannot_clear_it():
    meta = secrets.generate("AG_PW", ["ag.example"])
    g = consent.open_reveal("AG_PW", meta["rev"])
    r = consent.reveal(g["token"], consent.Principal.agent("worker"))
    assert r["outcome"] == "self_approval_refused" and "value" not in r
    r = consent.resolve(g["token"], True, consent.Principal.link())
    assert r["outcome"] == "wrong_kind"
    assert consent.state(g["id"]) == "open"


def test_a_link_that_cannot_be_made_is_said_honestly(tmp_path, monkeypatch):
    from test_core import run
    from stick import tools as T
    app, srv = _app(tmp_path)
    ctx = T.ToolContext(app.cfg, app.store)

    def boom(*a, **k):
        raise consent.ConsentError("the gate store is gone")
    monkeypatch.setattr(consent, "open_reveal", boom)

    async def go():
        out = await T.run_tool("generate_password",
                               {"name": "HON_PW", "hosts": ["hon.example"]},
                               ctx, app)
        value = _value("HON_PW")                  # it was made and saved
        assert value not in out
        assert "No link could be made" in out and "sent to the owner" \
            not in out, out
        said = " ".join(b for _k, b in app.tg.sent)
        assert "could not make the one-time link" in said
        assert value not in said and "/r/" not in said

    run(go())
    srv.stop()


def test_the_tool_is_offered_with_the_browser_and_never_unattended_or_to_a_guest(
        tmp_path):
    from stick import tools as T
    # the worker carries it, a browser pin keeps it, and it has a handler
    assert any(t["function"]["name"] == "generate_password"
               for t in T.WORKER_TOOLS)
    assert T._toolset_of("generate_password") == "browser"
    # a job he did not mark cannot change his passwords, and neither can a
    # group guest
    assert "generate_password" in T.REDUCED_BLOCKED
    assert "generate_password" in T.GROUP_GUEST_BLOCKED

    class Ctx:
        scheduled_reduced = True
        enabled_toolsets = None
        offered = None
    names = {t["function"]["name"] for t in T.worker_catalog(Ctx(), [])}
    assert "generate_password" not in names
    # the front never carries it: its schema has a budget, and the worker
    # is where a browser task runs
    assert not any(t["function"]["name"] == "generate_password"
                   for t in T.FRONT_TOOLS)
