"""The PARITY runner's count must not be able to flatter the suite.

An id with no check is UNCOVERED, never a pass, and a check that raises is a
FAIL that reaches the summary. Both are tested with stand-in checks, so the
test does not depend on what the app does today.
"""
import os
import re

from evals import parity


def test_an_id_with_no_check_is_uncovered_not_a_pass():
    async def ok():
        return None

    # THE STAND-IN IS PROVED AGAINST A GATE THIS TEST WRITES (main 12-18):
    # reading the real evals/gate.json made this assertion depend on ambient
    # state, and it was red on main for exactly that reason - the recorded
    # fingerprint belongs to the real check, so the stand-in could never
    # match it.
    out = parity.run(checks={"C5": ok},
                     gate={"C5": {"fingerprint": parity.fingerprint(ok),
                                  "proof": "test: PASS"}})
    by_id = {r["id"]: r for r in out}
    assert by_id["C5"]["status"] == "PASS", by_id["C5"]
    assert by_id["C6"]["status"] == "UNCOVERED", by_id["C6"]
    n_uncovered = sum(1 for r in out if r["status"] == "UNCOVERED")
    assert n_uncovered == len(parity.REGISTER) - 1, n_uncovered


def test_a_failing_check_is_a_failure_in_the_summary():
    async def bad():
        assert False, "the register claims this and the tree does not do it"

    out = parity.run(checks={"C9": bad})
    line = [r for r in out if r["id"] == "C9"][0]
    assert line["status"] == "FAIL", line
    text = parity.report(out)
    assert "0 of" in text and "fail" in text, text
    assert "! C9" in text, text


def test_a_crashing_check_is_a_failure_too():
    async def boom():
        raise RuntimeError("kaboom")

    out = parity.run(checks={"C6": boom})
    line = [r for r in out if r["id"] == "C6"][0]
    assert line["status"] == "FAIL" and "kaboom" in line["detail"], line


def test_the_register_is_non_empty_and_every_id_reaches_a_status():
    """The register is the source of truth; the doc no longer cites its ids.

    docs/COMPARISON.md used to name PARITY ids in its Instinct column, and this
    test used to check that every id the doc named was in the register. The doc
    stopped citing ids on 12-18 because they collided three ways with the ids in
    docs/BEHAVIOUR-FROM-INS-CHATS.md, so that assertion now passes on an empty
    set - a green test holding nothing. The property worth holding is
    register-only: the register has entries, and every entry comes back from a
    run with a status rather than being silently dropped.
    """
    assert parity.REGISTER, "the register is empty"
    out = parity.run(checks={})
    got = [r["id"] for r in out]
    assert sorted(got) == sorted(parity.REGISTER), (
        "a register id was dropped from the run: "
        f"{sorted(set(parity.REGISTER) - set(got))}")
    allowed = {"PASS", "FAIL", "UNCOVERED", "SKIP", "UNPROVEN", "STALE"}
    bad = [r["id"] for r in out if r["status"] not in allowed]
    assert not bad, f"ids with a status the report cannot read: {bad}"
