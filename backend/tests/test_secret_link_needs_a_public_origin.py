"""A box with no public origin says so instead of promising a secret link.

Issue 100: public_base_url ships as "" and with it empty request_secret_link
refuses and sends nothing, so on a box that was never configured the link
does not exist at all. These tests pin that refusal end to end at the tool:

  * the shipped default really is empty (the dataclass, a config file that
    leaves the key out, and config.example.yaml), and a booted app hands
    that empty origin to consent;
  * request_secret with that origin answers "error:", names the missing
    public link, says nothing was sent, and never says a link is on its way;
  * nothing reached the owner, no consent gate was opened, and the secret's
    name is not held - once a public origin is configured, the very same
    name is asked for and the link goes out.

Properties, not sentences: the checks are the key phrases the refusal
carries (public link / public_base_url, nothing was sent), so rewording it
stays green and dropping the refusal turns it red.
"""
import dataclasses
import os

import yaml

from solus import config as config_mod
from solus import consent
from solus import tools as T

from test_core import make_app, run

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _sent_texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def _no_link_went_out(app):
    for body in _sent_texts(app):
        low = body.lower()
        assert "/s/" not in body, body
        assert "one-time link" not in low, body
        assert "link to save" not in low, body


def test_public_base_url_ships_empty(tmp_path):
    fields = {f.name: f for f in dataclasses.fields(config_mod.Config)}
    assert fields["public_base_url"].default == ""

    # a config file that never mentions it loads as "", not some fallback
    p = tmp_path / "c.yaml"
    p.write_text("deployment: x\ntelegram:\n  enabled: false\n  token_env: T\n"
                 "  allowed_users: [1]\npaths:\n  data: " + str(tmp_path) +
                 "\nlimits:\n  workers: 1\n"
                 "providers:\n  - name: n\n    base_url: https://x/v1\n"
                 "    api_key_env: SOLUS_TEST_ORIGIN_KEY\n    model: m\n")
    os.environ["SOLUS_TEST_ORIGIN_KEY"] = "sk-x"
    try:
        assert config_mod.load(str(p)).public_base_url == ""
    finally:
        os.environ.pop("SOLUS_TEST_ORIGIN_KEY", None)

    # and the example a new box is set up from leaves it empty too
    with open(os.path.join(BACKEND, "config.example.yaml"),
              encoding="utf-8") as f:
        example = yaml.safe_load(f)
    assert not (example.get("public_base_url") or "")


def test_request_secret_with_no_public_origin_refuses_and_sends_nothing(
        tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        # the app booted on the shipped default and handed it to consent
        assert app.cfg.public_base_url == ""
        assert consent.base_url() == ""
        consent.configure(app.cfg.data_dir, "", 900)
        ctx = T.ToolContext(app.cfg, app.store)
        before = list(app.tg.sent)

        out = run(T.run_tool("request_secret",
                             {"name": "SHOP_PW", "hosts": ["shop.example"],
                              "why": "to sign in"}, ctx, app))

        low = out.lower()
        assert out.startswith("error:"), out
        assert "public" in low, out                 # says what is missing
        assert "nothing was sent" in low, out
        assert "never say a link is on its way" in low, out
        assert "asked the owner" not in low, out
        assert "{{secret:" not in out, out
        assert "sent to him" not in low, out

        # nothing reached the owner
        assert app.tg.sent == before, app.tg.sent
        _no_link_went_out(app)
        # no gate was opened pretending a link exists
        assert consent.open_gates() == [], consent.open_gates()
    finally:
        srv.stop()


def test_the_refused_name_is_not_held_against_the_next_ask(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        consent.configure(app.cfg.data_dir, "", 900)
        ctx = T.ToolContext(app.cfg, app.store)
        args = {"name": "SHOP_PW", "hosts": ["shop.example"]}

        first = run(T.run_tool("request_secret", dict(args), ctx, app))
        assert first.startswith("error:"), first
        # asking again on the same empty origin is the same honest refusal,
        # not "he already has an open link" for a link that was never sent
        again = run(T.run_tool("request_secret", dict(args), ctx, app))
        assert again.startswith("error:"), again
        assert "open link" not in again.lower(), again
        assert "nothing was sent" in again.lower(), again
        assert consent.open_gates() == []
        _no_link_went_out(app)

        # the owner sets a public origin: the same name now goes through
        app.cfg.public_base_url = "https://solus.test"
        consent.configure(app.cfg.data_dir, "https://solus.test", 900)
        ok = run(T.run_tool("request_secret", dict(args), ctx, app))
        assert not ok.startswith("error:"), ok
        assert "asked the owner" in ok, ok
        gates = [g for g in consent.open_gates() if g.get("kind") == "secret"]
        assert [g["secret_name"] for g in gates] == ["SHOP_PW"], gates
        assert any("https://solus.test/s/" in b for b in _sent_texts(app))
    finally:
        consent.configure("", "", 900)
        srv.stop()
