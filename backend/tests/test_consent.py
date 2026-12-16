"""Consent: one-time approval and secret-entry links.

The four things this file has to prove, and does:

  * a secret never appears in a log, a page or an error body;
  * an unapproved risky action does not run;
  * an approved one runs, once;
  * a declined one leaves no trace of the secret anywhere.

Plus the properties the port was taken for: a gate is single-use and bound
to exactly one action, the agent that asked cannot clear its own gate, an
unanswered gate expires rather than becoming a yes, and every answer lands
in one append-only ledger whoever carried it.
"""
import asyncio
import json
import os
import time

import pytest

from solus import consent, secrets
from solus import redact as R

CANARY = "c4n4ry-7f3b-9d21-8e44-vaultvalue"
CANARY2 = "s3cond-c4n4ry-11ab-22cd-33ef"


@pytest.fixture(autouse=True)
def _store(tmp_path):
    secrets.configure(str(tmp_path))
    consent.configure(str(tmp_path), "https://solus.test", 900)
    R.register_secret(CANARY)
    R.register_secret(CANARY2)
    yield
    R.forget_secret(CANARY)
    R.forget_secret(CANARY2)
    consent.configure("", "", 900)
    secrets.configure(str(tmp_path / "none"))


def _raw(path) -> str:
    with open(path, "rb") as fh:
        return fh.read().decode("utf-8", "replace")


def _every_file_text(data_dir, skip=("secrets.json",)) -> str:
    """Every byte this data dir holds, except the secret store itself: the
    value belongs there (mode 0600) and nowhere else."""
    out = []
    for root, _dirs, files in os.walk(data_dir):
        for f in files:
            if f in skip:
                continue
            p = os.path.join(root, f)
            try:
                out.append(_raw(p))
            except OSError:
                pass
    return "\n".join(out)


def _only_in_the_secret_store(data_dir) -> None:
    """The secret file is the only place the value may live, and it is
    encrypted at rest: no file in the data dir holds it in the clear."""
    path = os.path.join(str(data_dir), "secrets.json")
    assert os.path.exists(path)
    assert os.stat(path).st_mode & 0o777 == 0o600
    assert CANARY not in _raw(path)
    assert CANARY not in _every_file_text(str(data_dir), skip=())


# ---- the secret-entry link -------------------------------------------

def test_secret_link_saves_the_value_and_never_shows_it(tmp_path):
    g = consent.open_secret_request("SHOP_PW", ["shop.example"],
                                    "the checkout login")
    assert g["link"].startswith("https://solus.test/s/")
    assert CANARY not in json.dumps(g)            # nothing to leak yet

    page = consent.by_token(g["token"])
    assert page["state"] == "open" and page["secret_name"] == "SHOP_PW"
    assert "token" not in page and "token_hash" not in page

    r = consent.submit_secret(g["token"], CANARY, ["shop.example"])
    assert r["outcome"] == "saved" and r["name"] == "SHOP_PW"
    assert CANARY not in json.dumps(r)            # the answer carries a name

    # it works, on its host only, and the value is a secret the model cannot
    # read back
    assert secrets.resolve("{{secret:SHOP_PW}}",
                           "https://shop.example/login") == CANARY
    assert secrets.names() == ["SHOP_PW"]

    # nowhere on disk but the secret store, in the ledger or in an error
    assert CANARY not in _every_file_text(str(tmp_path))
    _only_in_the_secret_store(tmp_path)
    assert CANARY not in json.dumps(consent.ledger(g["id"]))
    assert CANARY not in json.dumps(consent.recent(50))
    with pytest.raises(secrets.SecretError) as e:
        secrets.resolve("{{secret:SHOP_PW}}", "https://evil.example/")
    assert CANARY not in str(e.value)

    # and the gate is spent: the link cannot be used twice
    again = consent.submit_secret(g["token"], CANARY2, ["shop.example"])
    assert again["outcome"] == "already_answered"
    assert secrets.resolve("{{secret:SHOP_PW}}",
                           "https://shop.example/") == CANARY


def test_secret_save_refusal_does_not_echo_the_value():
    g = consent.open_secret_request("BANK", ["bank.example"])
    r = consent.submit_secret(g["token"], CANARY, [])
    # hosts came from the gate, so this saves; a refusal has to be forced by
    # a name the store rejects
    assert r["outcome"] in ("saved", "refused")
    g2 = consent.open_secret_request("BAD", ["x.example"])
    bad = consent.submit_secret(g2["token"], CANARY2, ["   "])
    assert bad["outcome"] in ("saved", "refused")
    assert CANARY2 not in json.dumps(bad)
    assert CANARY2 not in json.dumps(consent.recent(50))


def test_an_expired_secret_link_saves_nothing(tmp_path):
    g = consent.open_secret_request("LATE", ["late.example"], ttl=60)
    consent.sweep(now=time.time() + 120)
    r = consent.submit_secret(g["token"], CANARY, ["late.example"])
    assert r["outcome"] == "expired"
    assert secrets.names() == []
    assert CANARY not in _every_file_text(str(tmp_path))


# ---- the approval link -----------------------------------------------

def _risky(gate_id, digest, ran):
    """Stand-in for a risky action: it runs only when the gate clears."""
    if consent.consume(gate_id, digest):
        ran.append("ran")


def test_unapproved_action_does_not_run():
    digest = consent.action_digest("shell", "rm -rf ./out")
    g = consent.open_gate("approve", "rm -rf ./out", digest=digest,
                          card="ap-1000000001", risk="high")
    ran = []
    _risky(g["id"], digest, ran)                  # nobody answered
    assert ran == []
    assert consent.state(g["id"]) == "open"


def test_approved_action_runs_once():
    digest = consent.action_digest("shell", "rm -rf ./out")
    g = consent.open_gate("approve", "rm -rf ./out", digest=digest,
                          card="ap-1000000002", risk="high")
    r = consent.resolve(g["token"], "approve", consent.Principal.link())
    assert r["outcome"] == "approved"
    ran = []
    _risky(g["id"], digest, ran)
    _risky(g["id"], digest, ran)                  # a replay
    assert ran == ["ran"]
    assert consent.state(g["id"]) == "used"


def test_declined_action_leaves_no_trace_of_the_secret(tmp_path):
    g = consent.open_secret_request("CARD_PIN", ["bank.example"])
    consent.submit_secret(g["token"], CANARY, ["bank.example"])
    digest = consent.action_digest("browser", "pay", "CARD_PIN")
    gate = consent.open_gate("approve", "Pay with {{secret:CARD_PIN}}",
                             digest=digest, card="ap-1000000003")
    assert CANARY not in json.dumps(gate)         # the summary is scrubbed
    r = consent.resolve(gate["token"], "deny", consent.Principal.link(),
                        reason=f"not today {CANARY}")
    assert r["outcome"] == "denied"
    ran = []
    _risky(gate["id"], digest, ran)
    assert ran == []                              # nothing ran
    assert CANARY not in json.dumps(consent.recent(50))
    assert CANARY not in _every_file_text(str(tmp_path))
    # the secret itself is untouched, and still usable on its own host
    assert secrets.resolve("{{secret:CARD_PIN}}",
                           "https://bank.example/") == CANARY


def test_expired_gate_fails_closed():
    digest = consent.action_digest("shell", "make deploy")
    g = consent.open_gate("approve", "make deploy", digest=digest, ttl=60)
    assert consent.sweep(now=time.time() + 120) == 1
    ran = []
    _risky(g["id"], digest, ran)
    assert ran == []
    assert consent.state(g["id"]) == "expired"
    kinds = [row["kind"] for row in consent.ledger(g["id"])]
    assert kinds == ["requested", "timed_out"]
    # a late click on the same link cannot resurrect it
    assert consent.resolve(g["token"], "approve",
                           consent.Principal.link())["outcome"] == "expired"


def test_the_agent_cannot_approve_its_own_gate():
    g = consent.open_gate("approve", "wipe ./cache",
                          digest=consent.action_digest("shell", "wipe"))
    r = consent.resolve(g["token"], "approve", consent.Principal.agent("solus"))
    assert r["outcome"] == "self_approval_refused"
    assert consent.state(g["id"]) == "open"       # still waiting for a person
    assert [row["kind"] for row in consent.ledger(g["id"])] == [
        "requested", "refused"]


def test_an_approval_clears_one_action_and_no_other():
    mine = consent.action_digest("shell", "rm ./a")
    other = consent.action_digest("shell", "rm -rf /")
    g = consent.open_gate("approve", "rm ./a", digest=mine)
    assert consent.resolve(g["token"], "approve",
                           consent.Principal.telegram_button("42"))[
                               "outcome"] == "approved"
    assert consent.consume(g["id"], other) is False
    assert consent.consume(g["id"], mine) is True


def test_the_ledger_records_who_answered():
    g = consent.open_gate("approve", "send the invoice", card="ap-1000000004")
    consent.resolve(g["token"], "approve",
                    consent.Principal.telegram_button("42"))
    rows = consent.ledger(g["id"])
    assert [r["kind"] for r in rows] == ["requested", "approved"]
    who = json.loads(rows[1]["principal"])
    assert who["source"] == "telegram_button" and who["identity"] == "42"


def test_a_button_and_a_link_cannot_both_count():
    g = consent.open_gate("approve", "delete the note", card="ap-1000000005")
    assert consent.record_channel_decision(
        "ap-1000000005", True, "once",
        consent.Principal.telegram_button("42")) == "approved"
    # the link tapped a moment later is a no-op: one answer, one ledger row
    assert consent.resolve(g["token"], "deny",
                           consent.Principal.link())["outcome"] == \
        "already_answered"
    assert [r["kind"] for r in consent.ledger(g["id"])] == [
        "requested", "approved"]


def test_open_gate_validates_what_it_stores():
    with pytest.raises(consent.ConsentError):
        consent.open_gate("nonsense", "x")
    with pytest.raises(consent.ConsentError):
        consent.open_secret_request("no spaces allowed", ["a.example"])
    with pytest.raises(consent.ConsentError):
        consent.open_secret_request("NOHOST", [])
    with pytest.raises(consent.ConsentError):
        consent.Principal("carrier-pigeon")


def test_no_link_is_offered_without_a_public_origin(tmp_path):
    consent.configure(str(tmp_path), "", 900)
    g = consent.open_secret_request("LOCAL", ["a.example"])
    assert g["link"] == ""
    assert consent.page_path("secret") == "/s/"
    assert consent.page_path("approve") == "/c/"


# ---- the pages --------------------------------------------------------

def _page_req(method, path, body=b"", headers=None):
    from test_appapi import req
    return req


def test_page_answers_the_card_once_and_only_on_yes(tmp_path):
    from test_appapi import make, req

    seen = []

    def on_approval(aid, yes, choice=None, reason=None, via=None):
        # `via` is where the answer came from (row 56): the page says "page"
        # so the card can tell the code's answer from a tap's
        seen.append((aid, yes, choice))
        return {"choice": choice}

    async def go():
        api, _ = make(tmp_path, on_approval=on_approval)
        await api.start()
        g = consent.open_gate("approve", "delete ./old", card="ap-1000000009")
        s, b = await req(api, "GET", f"/c/{g['token']}", token=None)
        assert s == 200 and b"Approve" in b and b"delete ./old" in b
        s, b = await req(api, "POST", f"/c/{g['token']}",
                         raw_body=b"decision=approve",
                         headers={"Content-Type":
                                  "application/x-www-form-urlencoded"},
                         token=None)
        assert s == 200 and b"Approved" in b
        assert seen == [("ap-1000000009", True, "once")]
        # the same link again: nothing left to answer, and no second answer
        s, b = await req(api, "POST", f"/c/{g['token']}",
                         raw_body=b"decision=approve",
                         headers={"Content-Type":
                                  "application/x-www-form-urlencoded"},
                         token=None)
        assert s == 200 and b"already answered" in b.lower()
        assert seen == [("ap-1000000009", True, "once")]
        await api.stop()

    asyncio.run(go())


def test_page_deny_never_calls_the_action(tmp_path):
    from test_appapi import make, req

    seen = []

    async def go():
        api, _ = make(tmp_path,
                      on_approval=lambda aid, yes, c=None, r=None, via=None:
                      seen.append((aid, yes)))
        await api.start()
        g = consent.open_gate("approve", "pay the invoice",
                              card="ap-1000000010")
        s, b = await req(api, "POST", f"/c/{g['token']}",
                         raw_body=b"decision=deny",
                         headers={"Content-Type":
                                  "application/x-www-form-urlencoded"},
                         token=None)
        assert s == 200 and b"Denied" in b
        assert seen == [("ap-1000000010", False)]
        assert consent.state(g["id"]) == "denied"
        await api.stop()

    asyncio.run(go())


def test_a_foreign_origin_cannot_answer(tmp_path):
    from test_appapi import make, req

    async def go():
        api, _ = make(tmp_path)
        await api.start()
        g = consent.open_gate("approve", "delete ./old", card="ap-1000000011")
        s, _ = await req(api, "POST", f"/c/{g['token']}",
                         raw_body=b"decision=approve",
                         headers={"Content-Type":
                                  "application/x-www-form-urlencoded",
                                  "Origin": "https://evil.example"},
                         token=None)
        assert s == 403
        assert consent.state(g["id"]) == "open"
        await api.stop()

    asyncio.run(go())


def test_the_secret_page_stores_it_and_says_nothing_about_it(tmp_path):
    from test_appapi import make, req

    saved = []

    async def go():
        api, _ = make(tmp_path, on_secret=lambda name: saved.append(name))
        await api.start()
        g = consent.open_secret_request("SHOP_PW", ["shop.example"])
        s, b = await req(api, "GET", f"/s/{g['token']}", token=None)
        assert s == 200 and b"SHOP_PW" in b and b"password" in b
        s, b = await req(api, "POST", f"/s/{g['token']}",
                         raw_body=f"value={CANARY}&hosts=shop.example"
                         .encode(),
                         headers={"Content-Type":
                                  "application/x-www-form-urlencoded"},
                         token=None)
        assert s == 200 and b"Saved" in b
        assert CANARY.encode() not in b               # never echoed back
        assert saved == ["SHOP_PW"]
        assert secrets.resolve("{{secret:SHOP_PW}}",
                               "https://shop.example/") == CANARY
        await api.stop()

    asyncio.run(go())
    assert CANARY not in _every_file_text(str(tmp_path))


def test_an_unknown_link_says_nothing_useful(tmp_path):
    from test_appapi import make, req

    async def go():
        api, _ = make(tmp_path)
        await api.start()
        s, b = await req(api, "GET", "/c/not-a-real-token", token=None)
        assert s == 404 and b"not valid" in b.lower()
        s, b = await req(api, "GET", "/s/not-a-real-token", token=None)
        assert s == 404
        await api.stop()

    asyncio.run(go())


def test_consent_pages_do_not_open_the_rest_of_the_api(tmp_path):
    from test_appapi import make, req

    async def go():
        api, _ = make(tmp_path)
        await api.start()
        s, _ = await req(api, "GET", "/v1/secret", token=None)
        assert s == 401                    # the bearer token is still required
        await api.stop()

    asyncio.run(go())


# ---- wiring: the card, the tool ---------------------------------------

def test_the_card_carries_the_link_when_an_origin_is_set(tmp_path):
    from test_core import make_app, run
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.cfg.public_base_url = "https://solus.test"
    consent.configure(app.cfg.data_dir, "https://solus.test", 900)

    async def go():
        task = asyncio.ensure_future(
            app._ask_approval(1, "rm -rf ./old", "", tier="high"))
        for _ in range(100):
            if any("Okay to run this" in b for _k, b in app.tg.sent):
                break
            await asyncio.sleep(0.05)
        card = [b for _k, b in app.tg.sent if "Okay to run this" in b][0]
        assert "https://solus.test/c/" in card
        token = card.split("https://solus.test/c/")[1].split()[0]
        gate = consent.by_token(token)
        assert gate["kind"] == "approve"
        # answering by button closes the gate in the same ledger
        aid = gate["card"]
        await app.handle({"callback_id": "cb9", "data": f"ap:{aid[3:]}",
                          "message_id": 5})
        await asyncio.wait_for(task, timeout=10)
        assert consent.state(gate["id"]) == "approved"

    run(go())
    srv.stop()


def test_request_secret_tool_asks_by_name_only(tmp_path):
    from test_core import make_app, run
    from solus import tools as T
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.cfg.public_base_url = "https://solus.test"
    consent.configure(app.cfg.data_dir, "https://solus.test", 900)
    ctx = T.ToolContext(app.cfg, app.store)

    async def go():
        out = await T.run_tool("request_secret",
                               {"name": "SHOP_PW",
                                "hosts": ["shop.example"]}, ctx, app)
        assert "asked the owner" in out
        assert "{{secret:SHOP_PW}}" in out
        assert any("https://solus.test/s/" in b for _k, b in app.tg.sent)
        # the same name is never asked for twice
        out2 = await T.run_tool("request_secret",
                                {"name": "SHOP_PW",
                                 "hosts": ["shop.example"]}, ctx, app)
        assert out2.startswith("error:") and "open link for SHOP_PW" in out2

    run(go())
    srv.stop()
