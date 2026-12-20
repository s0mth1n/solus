"""The secret-name rule is in the schema, not only in a refusal (issue 33).

A model naming the item the way the owner would - "HDFC netbanking" - used to
learn the rule only by being refused, after the call, losing a step. Worse, it
could pick a different spelling on the retry than the one it later writes as
{{secret:NAME}}.

The rule is now one sentence in consent.py (`NAME_RULE`), used by the schema
descriptions in tools.py and by both refusals in consent.py, so the schema
cannot promise something the validator refuses.
"""
import pytest

from solus import consent, secrets, tools


def _props(tool):
    fn = next(t for t in list(tools.FRONT_TOOLS) + list(tools.WORKER_TOOLS)
              if t["function"]["name"] == tool)
    return fn["function"]["parameters"]["properties"]


@pytest.fixture(autouse=True)
def _store(tmp_path):
    secrets.configure(str(tmp_path))
    consent.configure(str(tmp_path), "https://solus.test", 900)
    yield
    consent.configure("", "", 900)
    secrets.configure(str(tmp_path / "none"))


def test_request_secret_schema_states_the_rule():
    desc = _props("request_secret")["name"]["description"]
    assert consent.NAME_RULE in desc
    assert "no spaces" in desc
    # the example is the point: the natural spelling is what got refused
    assert "hdfc_netbanking" in desc


def test_generate_password_schema_states_the_same_rule():
    desc = _props("generate_password")["name"]["description"]
    assert consent.NAME_RULE in desc


def test_the_sentence_is_what_the_validator_enforces():
    for good in ("hdfc_netbanking", "a", "A.b-c_9", "x" * 40):
        assert consent._NAME_OK.fullmatch(good), good
    for bad in ("HDFC netbanking", "x" * 41, "bank/acct", "x@y", ""):
        assert not consent._NAME_OK.fullmatch(bad), bad
    # the sentence names spaces as the refusal, and the pattern agrees
    assert "no spaces" in consent.NAME_RULE


def test_a_natural_name_is_refused_with_the_rule_in_the_refusal():
    with pytest.raises(consent.ConsentError) as e:
        consent.open_secret_request("HDFC netbanking", ["hdfcbank.com"])
    assert consent.NAME_RULE in str(e.value)
