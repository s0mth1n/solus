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
import re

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


def _section(out: str, status: str) -> str:
    """The block of the report that lists one status: its heading line and the
    indented id lines under it - so an assertion reads only what that block says.
    The headings come after the summary line; the per-id lines above it also
    start with the status, so they are not searched."""
    lines = out.splitlines()
    top = next((i for i, ln in enumerate(lines)
                if "PARITY checks pass" in ln), len(lines))
    for i, ln in enumerate(lines):
        if i > top and ln.startswith(status + " "):
            block = [ln]
            for nxt in lines[i + 1:]:
                if not nxt.startswith(" "):    # its ids are indented
                    break
                block.append(nxt)
            return "\n".join(block)
    return ""


def test_unproven_means_no_proof_and_stale_means_a_proof_that_moved():
    """Row 134: the gate must not read two different facts as one. A proof
    that exists and no longer matches the check is STALE, carrying both
    fingerprints, whether or not the proof recorded one; UNPROVEN is only
    the absence of a proof. Both are counted, and neither as a pass."""
    old = "deadbeefdead"
    gate = {
        # proved, and the check moved under the recorded fingerprint
        "C6": {"fingerprint": old, "proof": "abc1234: PASS"},
        # proved, but the proof predates fingerprints: still a proof
        "C5": {"proof": "fed4321: PASS"},
        # C9 has no entry: never proved
    }
    checks = {"C5": _green, "C6": _green, "C9": _green}
    res = parity.run(only="C", timeout=5.0, checks=checks, gate=gate)
    by = {r["id"]: r for r in res}
    now = parity.fingerprint(_green)

    assert by["C6"]["status"] == "STALE", by["C6"]
    assert old in by["C6"]["detail"] and now in by["C6"]["detail"], by["C6"]
    assert by["C5"]["status"] == "STALE", by["C5"]
    assert now in by["C5"]["detail"], by["C5"]
    assert "fed4321" in by["C5"]["detail"], by["C5"]
    assert by["C9"]["status"] == "UNPROVEN", by["C9"]
    assert old not in by["C9"]["detail"] and now not in by["C9"]["detail"], \
        by["C9"]

    out = parity.report(res)
    total = re.search(r"^(\d+) of (\d+) PARITY checks pass", out, re.M)
    assert total and total.group(1) == "0", out
    assert re.search(r"\b2 stale\b", out), out
    assert re.search(r"\b1 unproven\b", out), out
    stale, unproven = _section(out, "STALE"), _section(out, "UNPROVEN")
    assert "C5" in stale and "C6" in stale and "C9" not in stale, stale
    assert "C9" in unproven and "C5" not in unproven \
        and "C6" not in unproven, unproven
    # the UNPROVEN block must not describe a change: that is STALE's fact
    for word in ("scenario", "changed", "moved", "->", old, now):
        assert word not in unproven, (word, unproven)
