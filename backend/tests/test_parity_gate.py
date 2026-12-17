"""The PARITY gate: a pass is not a pass unless it was proved.

The register's count cannot lie in one direction only. Before this, a check
that passed was counted as a pass for ever: nothing recorded the scenario it
was proved with, and nothing recorded the tree it was green on. n8n-io/nod
gates its capability evals the same way - evals/gate.json holds a fingerprint
and a proof per scenario, and a scenario that is edited drops out of the gate
until it is proved again (docs/src/content/docs/contribute/evals.mdx, "What
the verdict means"). These pin the three ways Solus's count could still
flatter itself: a skip read as a pass, an edited scenario still counted, and
a red run still recording proofs.
"""
import json

from evals import parity


async def _green():
    return None


async def _red():
    raise AssertionError("the tree does not do this")


def _run(checks, gate):
    return parity.run(only="C5", timeout=5.0, checks=checks, gate=gate)


def test_a_skip_is_a_disposition_and_never_a_pass():
    res = _run({"C5": _green}, {"C5": {"skip": "the harness cannot see it"}})
    assert [r["status"] for r in res] == ["SKIP"], res
    assert res[0]["detail"] == "the harness cannot see it"
    out = parity.report(res)
    assert "0 of 1 PARITY checks pass" in out, out
    assert "1 skip" in out, out
    # and it says why, rather than only counting it
    assert "the harness cannot see it" in out, out


def test_a_scenario_edited_since_it_was_proved_is_stale():
    """The claim was proved and the check moved under it. That is STALE, not
    UNPROVEN, and the gate names the line that moved on both sides: a moved
    anchor must not read as a vanished thing (main 12-18)."""
    # the anchor this check was proved with, gone from the check it has now
    recorded = ("async def _green():\n"
                "    anchor = 'the old signature'\n"
                "    return None\n")
    gate = {"C5": {"fingerprint": "deadbeefdead", "source": recorded,
                   "proof": "abc1234: PASS"}}
    res = _run({"C5": _green}, gate)
    assert [r["status"] for r in res] == ["STALE"], res
    detail = res[0]["detail"]
    assert "deadbeefdead" in detail, detail
    assert parity.fingerprint(_green) in detail, detail
    assert "expected \"anchor = 'the old signature'\"" in detail, detail
    assert "found 'return None'" in detail, detail
    out = parity.report(res)
    assert "0 of 1 PARITY checks pass" in out, out
    assert "1 stale" in out, out
    assert "STALE" in out and "UNPROVEN" not in out, out


def test_a_stale_check_with_no_recorded_source_says_that():
    """A proof written before the gate kept the source cannot name the line,
    and says so rather than pretending the two hashes are the whole story."""
    res = _run({"C5": _green},
               {"C5": {"fingerprint": "deadbeefdead", "proof": "abc1234: PASS"}})
    assert [r["status"] for r in res] == ["STALE"], res
    assert "no recorded source" in res[0]["detail"], res[0]["detail"]


def test_a_proved_and_unchanged_scenario_is_a_pass():
    gate = {"C5": {"fingerprint": parity.fingerprint(_green),
                   "proof": "abc1234: PASS"}}
    res = _run({"C5": _green}, gate)
    assert [r["status"] for r in res] == ["PASS"], res


def test_a_red_scenario_fails_and_records_no_proof(tmp_path):
    gate_path = tmp_path / "gate.json"
    gate_path.write_text("{}", encoding="utf-8")
    res = _run({"C5": _red}, {})
    assert [r["status"] for r in res] == ["FAIL"], res
    parity.prove(res, {"C5": _red}, str(gate_path))
    written = json.loads(gate_path.read_text(encoding="utf-8"))
    assert "C5" not in written, written


def test_prove_records_the_fingerprint_and_the_tree(tmp_path):
    gate_path = tmp_path / "gate.json"
    gate_path.write_text("{}", encoding="utf-8")
    res = _run({"C5": _green}, {})
    assert [r["status"] for r in res] == ["UNPROVEN"], res
    parity.prove(res, {"C5": _green}, str(gate_path))
    written = json.loads(gate_path.read_text(encoding="utf-8"))
    assert written["C5"]["fingerprint"] == parity.fingerprint(_green)
    assert written["C5"]["proof"].endswith(": PASS"), written
    # the same gate now makes the same check a pass
    res2 = _run({"C5": _green}, written)
    assert [r["status"] for r in res2] == ["PASS"], res2


def test_prove_keeps_a_skip_as_a_skip(tmp_path):
    gate_path = tmp_path / "gate.json"
    gate_path.write_text(json.dumps({"C5": {"skip": "why"}}), encoding="utf-8")
    res = _run({"C5": _green}, json.loads(gate_path.read_text()))
    parity.prove(res, {"C5": _green}, str(gate_path))
    written = json.loads(gate_path.read_text(encoding="utf-8"))
    assert written["C5"] == {"skip": "why"}, written
