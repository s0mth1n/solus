"""A secret too short to be masked anywhere is refused when it is saved.

REDACT_MIN (8) is the length below which no path masks a value: scrub() is
per-process and best effort from 4, and the exact-match set the chat egress
path masks with starts at 8. save() took any non-empty value and
register_secret() ignores anything shorter, so a 4-7 character credential was
stored and then printed in clear on egress. The floor is now enforced where
the value arrives - the store - so every entry point refuses it: the app's
POST /v1/secret, the owner's one-time secret page, and the Google consent
exchange that saves the refresh token.

A value that is already stored below the floor is left alone: this refuses new
ones, it does not migrate or delete what the store holds.
"""

import asyncio
import json

import pytest

from stick import consent, redact, secrets

from test_appapi import make, req

SHORT = "q7x"                 # below the floor, never a real credential
AT_FLOOR = "q7x9f2m4"         # exactly REDACT_MIN


@pytest.fixture(autouse=True)
def _store(tmp_path):
    secrets.configure(str(tmp_path))
    redact._LITERALS.clear()
    yield
    redact._LITERALS.clear()
    consent.configure("", "", 900)
    secrets.configure(str(tmp_path / "none"))


def test_the_store_floor_is_the_length_the_redactor_registers():
    """One number, not two: the store refuses what register_secret ignores."""
    assert secrets.REDACT_MIN == 8
    assert secrets.SCRUB_MIN < secrets.REDACT_MIN
    redact.register_secret("q" * (secrets.REDACT_MIN - 1))
    assert "q" * (secrets.REDACT_MIN - 1) not in redact._LITERALS
    redact.register_secret("q" * secrets.REDACT_MIN)
    assert "q" * secrets.REDACT_MIN in redact._LITERALS


def test_a_value_below_the_floor_is_refused_with_the_reason():
    with pytest.raises(secrets.SecretError) as e:
        secrets.save("door_pin", SHORT, ["example.com"])
    msg = str(e.value)
    assert str(secrets.REDACT_MIN) in msg          # states the minimum
    assert "mask" in msg                           # and why it matters
    assert SHORT not in msg                        # never echoes the value
    assert secrets.names() == []


def test_the_app_route_refuses_it_with_the_reason(tmp_path):
    async def go():
        api, _ = make(tmp_path)
        await api.start()
        try:
            s, b = await req(api, "POST", "/v1/secret",
                             {"name": "door_pin", "value": SHORT,
                              "hosts": ["example.com"]})
        finally:
            await api.stop()
        return s, b

    status, body = asyncio.run(go())
    text = body.decode()
    assert status == 400
    assert str(secrets.REDACT_MIN) in text
    assert SHORT not in text
    assert secrets.names() == []


def test_the_owner_s_page_refuses_it_and_answers_without_the_value(tmp_path):
    consent.configure(str(tmp_path), "https://solus.test", 900)
    g = consent.open_secret_request("door_pin", ["example.com"], "the door")
    out = consent.submit_secret(g["token"], SHORT, ["example.com"])
    assert out["outcome"] == "refused"
    assert str(secrets.REDACT_MIN) in out["why"]
    assert SHORT not in json.dumps(out)
    assert SHORT not in json.dumps(consent.ledger(g["id"]))
    assert secrets.names() == []


def test_a_value_at_the_floor_is_stored_and_the_egress_path_masks_it():
    secrets.save("door_pin", AT_FLOOR, ["example.com"])
    assert secrets.names() == ["door_pin"]
    assert AT_FLOOR in redact._LITERALS
    assert AT_FLOOR not in redact.redact_literals("the pin is " + AT_FLOOR)


def test_a_short_value_already_stored_still_resolves_and_is_not_deleted():
    # what the store already holds below the floor: written by its own writer
    secrets._write({"door_pin": {"value": SHORT, "hosts": ["example.com"]}})
    assert secrets.names() == ["door_pin"]
    assert secrets.resolve("{{secret:door_pin}}",
                           "https://example.com/x") == SHORT
    secrets.save("api_key", AT_FLOOR, ["example.com"])
    assert sorted(secrets.names()) == ["api_key", "door_pin"]
    assert secrets.short_values() == 1
