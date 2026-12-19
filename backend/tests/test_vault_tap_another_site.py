"""A saved item used on a site it is not saved for, after the owner taps
(issue 100, piece 1).

What this file proves:

  * a fill of an item saved for https://a.example on https://b.example
    types nothing, opens ONE ordinary /c/ approve gate that names the item
    and the target origin, and sends the owner its one-time link;
  * after he taps Allow once the same fill types the value, the consent
    ledger's approval row says which item, which origin and which choice, and
    the result carries filled_fields/kind/origin/success and never the value;
  * ALLOW ONCE DOES NOT CARRY OVER: a third fill on that origin asks again;
  * Always allow stores the origin on the item (visible, revocable); later
    fills need no tap, and each one is a ledger row;
  * revoking it refuses the next fill and asks again;
  * deny, an expired link, an expired approval, no public origin and a failed
    send all type nothing; the agent principal cannot clear the gate, and the
    agent's browser will not open the page;
  * nothing the model sees carries the link, its token or the value;
  * browser_type and browser_fill with {{secret:NAME}} go through the same
    gate.
"""
import asyncio
import json
import re
import time

import pytest

from solus import browser as B
from solus import consent, secrets, vaultgate

PUBLIC = "https://solus.test"
A = "https://a.example"
BO = "https://b.example"
VALUE = "tap-value-5521-zq"
FORM = {"Content-Type": "application/x-www-form-urlencoded"}


@pytest.fixture(autouse=True)
def _store(tmp_path):
    secrets.configure(str(tmp_path))
    consent.configure(str(tmp_path), PUBLIC, 900)
    vaultgate.set_notifier(None)
    yield
    vaultgate.set_notifier(None)
    consent.configure("", "", 900)
    secrets.configure(str(tmp_path / "none"))


class FakePage:
    """A browser that records what would have reached the page."""

    def __init__(self, url):
        self.url = url
        self.scripts = []          # browser_vault's in-page fill script
        self.typed = []            # browser_type (selector path)
        self.filled = []           # browser_fill

    async def info(self):
        return {"url": self.url, "title": "Sign in"}

    async def _eval(self, script, timeout=10):
        self.scripts.append(script)
        return "ok"

    async def type(self, selector, value, submit=False, origin=None):
        self.typed.append((selector, value, origin))
        return True

    async def fill(self, fields, submit=False, origin=None):
        self.filled.append(([dict(f) for f in fields], origin))
        return [{"ok": True, "k": f["selector"]} for f in fields]

    def reached(self) -> bool:
        blob = json.dumps([self.scripts, self.typed, self.filled])
        return VALUE in blob


class Owner:
    """A notifier standing in for the agent's _say: keeps what he was sent."""

    def __init__(self, ok=True):
        self.sent = []
        self.ok = ok

    async def __call__(self, text, name="", gate=""):
        self.sent.append(text)
        return self.ok

    def token(self, i=-1):
        links = [t for t in self.sent if PUBLIC + "/c/" in t]
        assert links, self.sent
        return links[i].split(PUBLIC + "/c/")[1].split()[0]


def _save():
    secrets.save("SHOP_PW", VALUE, hosts=["a.example"], origins=[A])


def _fill(page, name="SHOP_PW"):
    return B.run("browser_vault", {"action": "fill", "name": name,
                                   "selector": "#pw"}, page, ".")


def _vault_gates(state=None):
    with consent._db() as conn:
        rows = conn.execute("SELECT * FROM gates ORDER BY created_at").fetchall()
    out = [consent._pub(r) for r in rows if consent.is_vault_use(r)]
    return [g for g in out if state is None or g["state"] == state]


def _rows(kind):
    return [r for r in consent.recent(200) if r["kind"] == kind]


def _clean(out):
    """What the model sees has no value, no link and no token in it, and is
    not merely masked."""
    assert VALUE not in out
    assert "[redacted]" not in out and "[secret]" not in out, out
    assert PUBLIC not in out and "/c/" not in out, out


# ---------- the acceptance test named in the issue ----------

def test_a_secret_saved_for_one_site_fills_on_another_after_the_owner_taps(
        tmp_path):
    from test_appapi import make, req
    from test_core import make_app, run
    app, srv = make_app(tmp_path / "app", {"front": [], "worker": []})
    app.cfg.public_base_url = PUBLIC
    secrets.configure(app.cfg.data_dir)
    consent.configure(app.cfg.data_dir, PUBLIC, 900)
    vaultgate.set_notifier(app._vault_link_notify)   # what boot installs
    _save()
    page = FakePage(BO + "/login")

    async def go():
        # 1. the first fill on b: nothing typed, one gate, a link to him
        out1 = await _fill(page)
        assert out1.startswith("error:"), out1
        assert not page.reached() and not page.scripts
        _clean(out1)
        gates = _vault_gates()
        assert len(gates) == 1, gates
        g = gates[0]
        assert g["kind"] == "approve" and g["state"] == "open"
        assert g["secret_name"] == "SHOP_PW" and g["hosts"] == [BO]
        assert "SHOP_PW" in g["summary"] and BO in g["summary"]
        links = [b for _k, b in app.tg.sent if PUBLIC + "/c/" in b]
        assert len(links) == 1, app.tg.sent
        assert "SHOP_PW" in links[0] and BO in links[0]
        assert VALUE not in json.dumps(app.tg.sent)
        token = links[0].split(PUBLIC + "/c/")[1].split()[0]
        assert token not in out1

        # 2. he taps Allow once on the page (the link's token, no bearer)
        api, _ = make(tmp_path / "api")
        await api.start()
        try:
            s, body = await req(api, "POST", f"/c/{token}", token=None,
                                raw_body=b"decision=approve&choice=once",
                                headers=FORM)
        finally:
            await api.stop()
        assert s == 200 and b"Allowed once" in body, body

        # 3. the same fill now types the value
        out2 = await _fill(page)
        assert not out2.startswith("error:"), out2
        got = json.loads(out2)
        assert got["success"] is True and got["filled_fields"] == 1, got
        assert got["origin"] == BO and got["kind"] == "login"
        assert {"filled_fields", "kind", "origin", "success"} <= set(got)
        _clean(out2)
        assert VALUE in page.scripts[-1]          # it reached the page

        # 4. the ledger's approval row names the item, origin and choice
        led = consent.ledger(g["id"])
        appr = [r for r in led if r["kind"] == "approved"]
        assert len(appr) == 1, led
        assert "origin=" + BO in appr[0]["reason"]
        assert "choice=once" in appr[0]["reason"]
        assert "item=SHOP_PW" in appr[0]["reason"]
        assert appr[0]["ts"] > 0
        assert json.loads(appr[0]["principal"])["source"] == "link"
        assert any(r["kind"] == "used" and "origin=" + BO in r["reason"]
                   for r in led), led
        assert secrets.granted_origins("SHOP_PW") == []   # nothing remembered

        # 5. ALLOW ONCE DOES NOT CARRY OVER: a third fill asks again
        n = len(page.scripts)
        out3 = await _fill(page)
        assert out3.startswith("error:"), out3
        assert len(page.scripts) == n
        _clean(out3)
        assert len(_vault_gates("open")) == 1
        assert len([b for _k, b in app.tg.sent if PUBLIC + "/c/" in b]) == 2

    run(go())
    srv.stop()


# ---------- always allow, and revoking it ----------

def test_always_allow_needs_no_second_tap_and_each_use_is_a_ledger_row():
    _save()
    owner = Owner()
    vaultgate.set_notifier(owner)
    page = FakePage(BO + "/login")

    async def go():
        assert (await _fill(page)).startswith("error:")
        token = owner.token()
        r = consent.resolve(token, "approve", consent.Principal.link(),
                            choice="always")
        assert r["outcome"] == "approved"
        # the permission exists the moment he taps, and it is visible
        assert secrets.granted_origins("SHOP_PW") == [BO]
        row = [e for e in secrets.listing() if e["name"] == "SHOP_PW"][0]
        assert row["allowed_by_tap"] == [BO]
        lst = json.loads(await B.run("browser_vault", {"action": "list"},
                                     page, "."))
        assert lst["items"][0]["allowed_by_tap"] == [BO]
        assert BO not in lst["items"][0]["origins"]     # kept apart
        g = _vault_gates()[0]
        assert g["state"] == "used" and g["choice"] == "always"
        appr = [x for x in consent.ledger(g["id"]) if x["kind"] == "approved"]
        assert "choice=always" in appr[0]["reason"]
        assert "origin=" + BO in appr[0]["reason"]
        # later fills: no tap, no new gate, no new link, one row each
        for _ in range(2):
            got = json.loads(await _fill(page))
            assert got["success"] is True and got["origin"] == BO
        assert len(owner.sent) == 1
        assert len(_vault_gates()) == 1
        used = [x for x in consent.ledger(g["id"]) if x["kind"] == "used"]
        assert len(used) == 2, used
        for x in used:
            assert "choice=always" in x["reason"]
            assert "origin=" + BO in x["reason"]
            assert "item=SHOP_PW" in x["reason"]

    asyncio.run(go())


def test_revoking_an_always_allow_refuses_the_next_fill_and_asks_again():
    _save()
    owner = Owner()
    vaultgate.set_notifier(owner)
    page = FakePage(BO + "/login")

    async def go():
        await _fill(page)
        consent.resolve(owner.token(), "approve", consent.Principal.link(),
                        choice="always")
        assert json.loads(await _fill(page))["success"] is True
        grant_gate = _vault_gates()[0]["id"]
        out = json.loads(await B.run(
            "browser_vault", {"action": "revoke", "name": "SHOP_PW",
                              "origin": BO}, page, "."))
        assert out == {"name": "SHOP_PW", "origin": BO, "revoked": True}
        assert secrets.granted_origins("SHOP_PW") == []
        assert "allowed_by_tap" not in secrets.listing()[0]
        assert any(r["kind"] == "revoked" and "origin=" + BO in r["reason"]
                   for r in consent.ledger(grant_gate))
        # the next fill on b is refused, types nothing, and asks again
        n = len(page.scripts)
        again = await _fill(page)
        assert again.startswith("error:"), again
        assert len(page.scripts) == n
        assert len(_vault_gates("open")) == 1
        assert len(owner.sent) == 2
        # revoking what is not there says so; the saved origin is untouched
        out2 = json.loads(await B.run(
            "browser_vault", {"action": "revoke", "name": "SHOP_PW",
                              "origin": A}, page, "."))
        assert out2["revoked"] is False
        assert secrets.resolve_origin("SHOP_PW", A) == VALUE

    asyncio.run(go())


# ---------- every way it must type nothing ----------

def test_a_denied_link_types_nothing_and_does_not_ask_again_at_once():
    _save()
    owner = Owner()
    vaultgate.set_notifier(owner)
    page = FakePage(BO + "/")

    async def go():
        await _fill(page)
        r = consent.resolve(owner.token(), "deny", consent.Principal.link())
        assert r["outcome"] == "denied"
        g = _vault_gates()[0]
        deny = [x for x in consent.ledger(g["id"]) if x["kind"] == "denied"]
        assert "choice=deny" in deny[0]["reason"]
        assert "origin=" + BO in deny[0]["reason"]
        out = await _fill(page)
        assert out.startswith("error:") and "denied" in out, out
        assert not page.reached()
        assert len(owner.sent) == 1 and not _vault_gates("open")
        assert secrets.granted_origins("SHOP_PW") == []

    asyncio.run(go())


def test_an_expired_link_types_nothing():
    _save()
    owner = Owner()
    vaultgate.set_notifier(owner)
    page = FakePage(BO + "/")

    async def go():
        await _fill(page)
        consent.sweep(now=time.time() + 10_000)          # nobody answered
        r = consent.resolve(owner.token(), "approve",
                            consent.Principal.link(), choice="always")
        assert r["outcome"] == "expired"
        out = await _fill(page)
        assert out.startswith("error:")
        assert not page.reached()
        assert secrets.granted_origins("SHOP_PW") == []

    asyncio.run(go())


def test_an_allow_once_that_ran_out_of_time_types_nothing(monkeypatch):
    _save()
    owner = Owner()
    vaultgate.set_notifier(owner)
    page = FakePage(BO + "/")

    async def go():
        await _fill(page)
        consent.resolve(owner.token(), "approve", consent.Principal.link(),
                        choice="once")
        later = time.time() + 10_000
        monkeypatch.setattr(time, "time", lambda: later)
        out = await _fill(page)
        assert out.startswith("error:"), out
        assert not page.reached()

    asyncio.run(go())


def test_with_no_public_origin_no_gate_is_opened_and_the_refusal_says_so(
        tmp_path):
    consent.configure(str(tmp_path), "", 900)
    _save()
    owner = Owner()
    vaultgate.set_notifier(owner)
    page = FakePage(BO + "/")

    async def go():
        out = await _fill(page)
        assert out.startswith("error:")
        assert "public_base_url" in out and "nothing was typed" in out, out
        # the original sentence is still there: saved for, this page, how
        assert "SHOP_PW" in out and A in out and BO in out
        assert "was sent to the owner" not in out
        assert not page.reached()
        assert _vault_gates() == [] and owner.sent == []

    asyncio.run(go())


def test_a_link_that_could_not_be_sent_holds_nothing_and_says_so():
    _save()
    owner = Owner(ok=False)
    vaultgate.set_notifier(owner)
    page = FakePage(BO + "/")

    async def go():
        out = await _fill(page)
        assert out.startswith("error:") and "could not be sent" in out, out
        assert "was sent to the owner" not in out
        assert not page.reached()
        assert not _vault_gates("open")          # expired, not left open
        assert [g["state"] for g in _vault_gates()] == ["expired"]

    asyncio.run(go())


def test_a_second_fill_while_the_link_is_out_sends_no_second_link():
    _save()
    owner = Owner()
    vaultgate.set_notifier(owner)
    page = FakePage(BO + "/")

    async def go():
        await _fill(page)
        out = await _fill(page)
        assert "already waiting" in out, out
        assert len(owner.sent) == 1 and len(_vault_gates()) == 1
        assert not page.reached()

    asyncio.run(go())


def test_the_agent_cannot_clear_the_gate_or_open_its_page():
    _save()
    owner = Owner()
    vaultgate.set_notifier(owner)
    page = FakePage(BO + "/")

    async def go():
        await _fill(page)
        token = owner.token()
        r = consent.resolve(token, "approve", consent.Principal.agent("x"),
                            choice="always")
        assert r["outcome"] == "self_approval_refused"
        assert secrets.granted_origins("SHOP_PW") == []
        assert _vault_gates()[0]["state"] == "open"
        assert (await _fill(page)).startswith("error:")
        assert not page.reached()
        # and its own browser refuses the page, whatever the spelling
        for u in (f"{PUBLIC}/c/{token}", f"https://SOLUS.test:443/c/{token}",
                  f"{PUBLIC}//c/{token}", f"{PUBLIC}/%63/{token}"):
            out = await B.run("browser_open", {"url": u}, page, ".")
            assert out.startswith("error:") and "approval" in out, (u, out)
        assert _vault_gates()[0]["state"] == "open"

    asyncio.run(go())


def test_the_model_facing_error_never_holds_the_link_token_or_value():
    """Checked on _run_inner directly, before run()'s redactor: a handler
    that put the value or the link in its error must show here."""
    _save()
    owner = Owner()
    vaultgate.set_notifier(owner)
    page = FakePage(BO + "/")

    async def go():
        outs = [await B._run_inner("browser_vault",
                                   {"action": "fill", "name": "SHOP_PW",
                                    "selector": "#pw"}, page, "."),
                await B._run_inner("browser_type",
                                   {"selector": "#pw",
                                    "value": "{{secret:SHOP_PW}}"}, page, "."),
                await B._run_inner("browser_fill",
                                   {"fields": [{"selector": "#pw",
                                                "value": "{{secret:SHOP_PW}}"}]},
                                   page, ".")]
        token = owner.token()
        for out in outs:
            assert out.startswith("error:"), out
            assert token not in out and PUBLIC not in out and VALUE not in out
            assert "SHOP_PW" in out and BO in out
        assert not page.reached()

    asyncio.run(go())


# ---------- the other fill paths use the same gate ----------

def test_browser_type_and_fill_with_a_placeholder_go_through_the_tap():
    _save()
    owner = Owner()
    vaultgate.set_notifier(owner)
    page = FakePage(BO + "/signup")

    async def go():
        out = await B.run("browser_type", {"selector": "#pw",
                                           "value": "{{secret:SHOP_PW}}"},
                          page, ".")
        assert out.startswith("error:") and not page.typed
        consent.resolve(owner.token(), "approve", consent.Principal.link(),
                        choice="once")
        out = await B.run("browser_type", {"selector": "#pw",
                                           "value": "{{secret:SHOP_PW}}"},
                          page, ".")
        assert out == "Typed.", out
        assert page.typed == [("#pw", VALUE, BO)]

        # a form naming the item twice (password and confirm) spends ONE tap
        fields = [{"selector": "#pw", "value": "{{secret:SHOP_PW}}"},
                  {"selector": "#pw2", "value": "{{secret:SHOP_PW}}"}]
        out = await B.run("browser_fill", {"fields": fields}, page, ".")
        assert out.startswith("error:") and not page.filled
        consent.resolve(owner.token(), "approve", consent.Principal.link(),
                        choice="once")
        out = await B.run("browser_fill", {"fields": fields}, page, ".")
        assert "FAILED" not in out and not out.startswith("error"), out
        sent, origin = page.filled[-1]
        assert [f["value"] for f in sent] == [VALUE, VALUE] and origin == BO
        # and once spent, it asks again
        out = await B.run("browser_fill", {"fields": fields}, page, ".")
        assert out.startswith("error:") and len(page.filled) == 1

    asyncio.run(go())


def test_the_saved_origin_still_fills_with_no_tap_and_no_gate():
    _save()
    owner = Owner()
    vaultgate.set_notifier(owner)
    page = FakePage(A + "/login")

    async def go():
        got = json.loads(await _fill(page))
        assert got["success"] is True and got["origin"] == A
        assert owner.sent == [] and _vault_gates() == []

    asyncio.run(go())


# ---------- what a save or a change does to a grant ----------

def test_a_change_keeps_a_grant_and_a_fresh_save_drops_it():
    _save()
    assert secrets.grant_origin("SHOP_PW", BO, "cg-test")
    secrets.generate("SHOP_PW")                        # a change of value
    assert secrets.granted_origins("SHOP_PW") == [BO]
    secrets.save("SHOP_PW", VALUE + "-2", hosts=["a.example"], origins=[A])
    assert secrets.granted_origins("SHOP_PW") == []    # a fresh binding


# ---------- the page ----------

def test_the_page_offers_once_always_and_deny_and_other_gates_are_unchanged(
        tmp_path):
    from test_appapi import make, req
    _save()
    owner = Owner()
    vaultgate.set_notifier(owner)
    asyncio.run(_fill(FakePage(BO + "/")))
    vtoken = owner.token()
    other = consent.open_gate("approve", "run rm -rf build",
                              digest=consent.action_digest("x"))

    async def go():
        api, _ = make(tmp_path / "api")
        await api.start()
        try:
            s, page = await req(api, "GET", f"/c/{vtoken}", token=None)
            assert s == 200
            text = page.decode()
            assert "Allow once" in text and "Always allow" in text
            assert "Deny" in text
            assert "SHOP_PW" in text and BO in text
            assert re.search(r'name="choice" value="once"', text)
            assert re.search(r'name="choice" value="always"', text)
            assert VALUE not in text
            s, page = await req(api, "GET", f"/c/{other['token']}",
                                token=None)
            text = page.decode()
            assert ">Approve<" in text and "Always allow" not in text
            # Always allow from the page
            s, page = await req(api, "POST", f"/c/{vtoken}", token=None,
                                raw_body=b"decision=approve&choice=always",
                                headers=FORM)
            assert s == 200 and b"Always allowed" in page, page
            assert b"revoke" in page
        finally:
            await api.stop()
        assert secrets.granted_origins("SHOP_PW") == [BO]

    asyncio.run(go())
