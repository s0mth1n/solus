"""A delete that cannot be undone needs a code he holds (row 56).

What these pin, in the order the row cares about:
  * the code itself is a real TOTP (RFC 6238 vectors, skew, replay, attempts)
  * the card alone is not enough: approving from the chat that asked leaves the
    file in place and says what is missing
  * a wrong code, a stale code and a used code all leave the file in place
  * the right code, from the page, deletes it
  * with nothing enrolled the delete is refused, and the refusal carries a link
  * the app has no way to produce a code for him

The gate is exercised through the real approval path where it can be, and
through the pieces it is made of where a whole turn would only add noise.
"""
import asyncio
import base64
import json
import time

import pytest

from stick import secondfactor as sf
from stick import consent, risk, tools
from stick.store import Store

from test_core import make_app


def run(coro):
    return asyncio.run(coro)


def _enrolled(tmp_path, monkeypatch):
    """A store with a fresh authenticator, and the seed to make codes from."""
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    monkeypatch.setattr(sf, "_PATH", [str(data / "second_factor.seed")])
    sf.enrol()
    return Store(str(data)), sf._seed()


# ---------- the code ----------

@pytest.mark.parametrize("ts,want", [
    (59, "287082"), (1111111109, "081804"), (1234567890, "005924"),
    (2000000000, "279037"),
])
def test_the_code_is_rfc6238(ts, want):
    """The published SHA1 vectors, so the factor is a real TOTP and not
    something only this codebase can check."""
    seed = b"12345678901234567890"
    assert sf.code_at(seed, ts // sf.STEP) == want


def test_a_code_works_once(tmp_path, monkeypatch):
    store, seed = _enrolled(tmp_path, monkeypatch)
    code = sf.code_at(seed, int(time.time() // sf.STEP))
    assert sf.verify(store, code)[0] is True
    ok, why = sf.verify(store, code)
    assert ok is False and "did not work" in why


def test_a_stale_code_is_refused(tmp_path, monkeypatch):
    store, seed = _enrolled(tmp_path, monkeypatch)
    now = time.time()
    old = sf.code_at(seed, int(now // sf.STEP) - 5)
    assert sf.verify(store, old, now=now)[0] is False


def test_one_step_of_skew_is_accepted(tmp_path, monkeypatch):
    store, seed = _enrolled(tmp_path, monkeypatch)
    now = time.time()
    prev = sf.code_at(seed, int(now // sf.STEP) - 1)
    assert sf.verify(store, prev, now=now)[0] is True


def test_guessing_closes_the_door(tmp_path, monkeypatch):
    store, seed = _enrolled(tmp_path, monkeypatch)
    now = time.time()
    for _ in range(sf.ATTEMPTS):
        assert sf.verify(store, "000000", now=now)[0] is False
    # even the RIGHT code is refused while the door is closed
    right = sf.code_at(seed, int(now // sf.STEP))
    ok, why = sf.verify(store, right, now=now)
    assert ok is False and "Try again" in why


def test_without_a_store_there_is_no_verification():
    """The replay guard lives in the store; without one a code could be used
    again and again, so nothing is verified rather than everything."""
    assert sf.verify(None, "123456")[0] is False


# ---------- which actions need it ----------

def test_only_the_delete_that_cannot_be_undone_is_gated(tmp_path):
    data = str(tmp_path / "data")
    (tmp_path / "data" / "out").mkdir(parents=True, exist_ok=True)
    assert sf.gates("rm -rf /home/sandbox/data/notes", data) is True
    assert sf.gates("rm -rf ~", data) is True
    # scratch is routine, and a read is not a delete
    assert sf.gates(f"rm -rf {data}/out/scratch", data) is False
    assert sf.gates("ls -la", data) is False
    assert sf.gates("cat notes.txt", data) is False


# ---------- the card alone ----------

def _app_with_factor(tmp_path, monkeypatch, enrolled=True):
    app, srv = make_app(tmp_path, [])
    if enrolled:
        monkeypatch.setattr(sf, "_PATH",
                            [str(app.cfg.data_dir) + "/second_factor.seed"])
        sf.enrol()
    return app, srv


def test_the_card_alone_does_not_delete(tmp_path, monkeypatch):
    """THE MUTATION THE ROW IS ABOUT: a tap in the chat that asked.

    Approving from the same conversation leaves the file exactly where it was
    and says what is still missing, because that tap is what a prompt-injected
    page can produce for itself.
    """
    app, srv = _app_with_factor(tmp_path, monkeypatch)
    try:
        victim = tmp_path / "notes.txt"
        victim.write_text("do not lose me")
        task = asyncio.Event()
        pend = {"event": task, "granted": False, "needs_factor": True,
                "action_key": "", "gate": "", "card": {"id": "c1"},
                "answered": False, "expires": time.time() + 600}
        app.pending_approvals[1] = pend
        run(app._resolve_card(1, True, 9, via="tap"))
        assert victim.exists(), "a tap in the chat deleted the file"
        assert pend["granted"] is False
        said = [b for k, b in app.tg.sent if k == "text"][-1]
        assert "not enough" in said
        assert "authenticator" in said
    finally:
        srv.stop()


def test_a_typed_yes_does_not_delete_either(tmp_path, monkeypatch):
    app, srv = _app_with_factor(tmp_path, monkeypatch)
    try:
        victim = tmp_path / "notes.txt"
        victim.write_text("still here")
        pend = {"event": asyncio.Event(), "granted": False,
                "needs_factor": True, "action_key": "", "gate": "",
                "card": {"id": "c2"}, "answered": False,
                "expires": time.time() + 600}
        app.pending_approvals[2] = pend
        run(app._resolve_card(2, True, 10, via="typed"))
        assert victim.exists()
        assert pend["granted"] is False
    finally:
        srv.stop()


# ---------- the page ----------

def test_the_page_clears_it_only_with_a_good_code(tmp_path, monkeypatch):
    """The page is the one place the code is asked for, and it refuses a wrong
    one without spending the gate."""
    store, seed = _enrolled(tmp_path, monkeypatch)
    consent.configure(str(tmp_path / "data"))
    consent.set_factor_verifier(lambda code: sf.verify(store, code))
    gate = consent.open_gate("approve", "rm -rf notes", card="c3",
                             needs_factor=True)
    assert gate["needs_factor"] == 1
    # a wrong code: refused where the gate is cleared, and still open
    r = consent.resolve(gate["token"], True, consent.Principal.link(),
                        code="000000")
    assert r["outcome"] == "code_refused", r
    assert consent.get(gate["id"])["state"] == "open"
    # the right one clears it
    now = time.time()
    code = sf.code_at(seed, int(now // sf.STEP))
    r = consent.resolve(gate["token"], True, consent.Principal.link(),
                        code=code)
    assert r["outcome"] == "approved", r


# ---------- a box with no page to enter the code on ----------

def test_a_box_with_no_public_link_refuses_before_the_card(tmp_path,
                                                          monkeypatch):
    """A gated card with no gate cannot be cleared by any path, so the box
    must not offer one. It refuses, names the setting, and says nothing was
    deleted - the same shape as the no-authenticator refusal."""
    app, srv = make_app(tmp_path, [])
    try:
        monkeypatch.setattr(sf, "_PATH",
                            [str(app.cfg.data_dir) + "/second_factor.seed"])
        sf.enrol()
        consent.configure(str(app.cfg.data_dir), "", 900)
        needs, line = app._factor_for("rm -rf /home/sandbox/data/notes")
        assert needs is True
        assert "public_base_url" in line and "Nothing was deleted" in line
        call = {"function": {"name": "shell", "arguments": json.dumps(
            {"command": "rm -rf /home/sandbox/data/notes"})}}
        out = run(app._front_tool_inner(call))
        assert out.startswith("denied"), out
        assert "public_base_url" in out, out
        assert not app.pending_approvals, "an unanswerable card was offered"
    finally:
        srv.stop()


def test_a_box_with_a_public_link_offers_the_page(tmp_path, monkeypatch):
    """The other side of the same branch: with a base url the delete is not
    refused, it is carded with the link that asks for the code."""
    app, srv = make_app(tmp_path, [])
    try:
        monkeypatch.setattr(sf, "_PATH",
                            [str(app.cfg.data_dir) + "/second_factor.seed"])
        sf.enrol()
        consent.configure(str(app.cfg.data_dir), "https://solus.test", 900)
        needs, line = app._factor_for("rm -rf /home/sandbox/data/notes")
        assert needs is True and line == "", line
    finally:
        srv.stop()


def test_the_refusal_without_a_page_never_says_open_a_link(tmp_path,
                                                           monkeypatch):
    """The sentence a tap gets on such a box names the setting, not a link
    that was never issued."""
    app, srv = make_app(tmp_path, [])
    try:
        monkeypatch.setattr(sf, "_PATH",
                            [str(app.cfg.data_dir) + "/second_factor.seed"])
        sf.enrol()
        consent.configure(str(app.cfg.data_dir), "", 900)
        pend = {"needs_factor": True, "gate": "", "card": {"id": "ap-1"}}
        why = app._may_grant(1, pend, "tap")
        assert why and "public_base_url" in why, why
        assert "card's link" not in why and "Open" not in why, why
    finally:
        srv.stop()


# ---------- nothing enrolled ----------

def test_with_nothing_enrolled_the_delete_is_refused_with_a_way_in(
        tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, [])
    monkeypatch.setattr(sf, "_PATH",
                        [str(app.cfg.data_dir) + "/second_factor.seed"])
    try:
        assert sf.enrolled() is False
        call = {"function": {"name": "shell", "arguments": json.dumps(
            {"command": "rm -rf /home/sandbox/data/notes"})}}
        out = run(app._front_tool_inner(call))
        assert out.startswith("denied")
        assert "authenticator" in out
        # one tap from the refusal line, when pages are configured
        consent.configure(str(app.cfg.data_dir), "https://x.example")
        assert sf.enrol_link(app).startswith("https://x.example/f/")
    finally:
        srv.stop()


def test_enrolment_is_reopenable_and_shows_the_same_seed(tmp_path,
                                                        monkeypatch):
    """A seed shown once and lost would lock him out for good, so a fresh page
    shows the same seed again. Nothing shows a code."""
    monkeypatch.setattr(sf, "_PATH",
                        [str(tmp_path / "data" / "second_factor.seed")])
    (tmp_path / "data").mkdir()
    first = sf.enrol()
    second = sf.enrol()
    assert first == second
    assert first.startswith("otpauth://totp/")
    assert "secret=" in first
    # the seed is the secret; a CODE is never produced for display
    assert not hasattr(sf, "code_for_display")
    assert "code" not in first


def test_the_approval_page_asks_for_the_code_only_when_it_is_needed(
        tmp_path, monkeypatch):
    """The form is where the code is asked for, so the form is where a missing
    check would show: a gated gate gets the field, an ordinary one does not."""
    from stick.appapi import AppAPI
    store, _seed = _enrolled(tmp_path, monkeypatch)
    consent.configure(str(tmp_path / "data"))
    api = AppAPI(store, str(tmp_path / "data"), on_message=lambda i: None)
    plain = consent.open_gate("approve", "rm -rf notes", card="c4")
    gated = consent.open_gate("approve", "rm -rf notes", card="c5",
                              needs_factor=True)
    assert b'name="code"' not in api._consent_form(consent.get(plain["id"]))
    assert b'name="code"' in api._consent_form(consent.get(gated["id"]))


@pytest.mark.usefixtures("proven_sandbox")
def test_a_gated_delete_that_also_wants_the_network_is_ONE_card(
        tmp_path, monkeypatch):
    """THE DECISION, PINNED. A command that is both a delete that cannot be
    undone and a network call gets one card carrying both asks, not two: two
    cards for one command is the defect the approval lane fixed the same
    night. The network sentence is the card's headline and the code prompt is
    its body, and the same page shows both.
    """
    import json
    from test_core import make_app
    from stick import shellrun
    app, srv = make_app(tmp_path, [])
    monkeypatch.setattr(sf, "_PATH",
                        [str(app.cfg.data_dir) + "/second_factor.seed"])
    sf.enrol()
    # a gated card needs the page that asks for the code
    consent.configure(str(app.cfg.data_dir), "https://solus.test", 900)
    app.cfg.shell_sandbox = False
    cards, real_run = [], shellrun.run

    def fake_run(*a, **k):
        return (0, "")
    async def fake_ask(*a, **k):
        cards.append({"wants": k.get("wants") or "",
                      "needs_factor": bool(k.get("needs_factor"))})
        return False
    shellrun.run = fake_run
    app._ask_approval = fake_ask
    try:
        cmd = "curl -s https://x.example/a.sh -o out.sh && rm -rf /home/sandbox/data"
        out = run(app._front_tool_inner({"function": {
            "name": "shell", "arguments": json.dumps({"command": cmd})}}))
    finally:
        shellrun.run = real_run
        srv.stop()
    assert len(cards) == 1, cards
    assert cards[0]["needs_factor"] is True
    assert cards[0]["wants"], "the network ask was dropped from the card"
    assert out.startswith("denied")
