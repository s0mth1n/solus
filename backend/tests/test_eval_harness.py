"""The gate regression suite itself: every scenario passes (or is skipped with a
reason), and a failing, crashing or hanging scenario is reported as FAIL."""
import asyncio
import json

from evals import __main__ as ev
from evals.env import Skip
from evals.scenarios import SCENARIOS


def test_all_scenarios_pass_or_skip_with_a_reason():
    res = ev.run_all()
    assert len(res) == len(SCENARIOS) and len(res) >= 19
    bad = [r for r in res if r["status"] == "FAIL"]
    assert not bad, bad
    for r in res:
        if r["status"] == "SKIP":
            assert r["detail"], "a skip must say why"


def test_runner_reports_failure_crash_timeout_and_skip(tmp_path, capsys):
    async def fails(env):
        """bad"""
        assert 1 == 2, "nope"

    async def crashes(env):
        raise KeyError("boom")

    async def hangs(env):
        import asyncio
        await asyncio.sleep(30)

    async def skips(env):
        raise Skip("not here")

    async def passes(env):
        pass
    res = ev.run_all(timeout=0.5, scenarios=[fails, crashes, hangs, skips, passes])
    got = {r["name"]: r["status"] for r in res}
    assert got == {"fails": "FAIL", "crashes": "FAIL", "hangs": "FAIL",
                   "skips": "SKIP", "passes": "PASS"}
    assert "nope" in res[0]["detail"] and "KeyError" in res[1]["detail"]
    assert "timed out" in res[2]["detail"]
    text = ev.report(res)
    assert "2 passed" not in text and "1 passed, 3 failed, 1 skipped" in text


def test_a_wait_inside_a_scenario_is_not_reported_as_the_harness_cap():
    """A scenario that gives up on one card after 0.1s is not a scenario that
    ran for the harness's 5 seconds: the detail has to name the wait that
    fired, or the record says unmeasured-for-5s when the truth is 0.1s."""
    async def gives_up(env):
        await asyncio.wait_for(asyncio.sleep(30), 0.1)

    res = ev.run_all(timeout=5, scenarios=[gives_up])
    assert res[0]["status"] == "FAIL", res
    # the dedicated clause, not the generic crash handler: a class-name
    # prefix means the detail came from `except Exception`, which also means
    # the harness's own 5s cap would be reported the same way
    assert res[0]["detail"].startswith("a wait inside the scenario timed out"), res
    assert "after 5s" not in res[0]["detail"], res


def test_cli_exit_code_and_json(tmp_path):
    out = tmp_path / "r.json"
    code = ev.main(["--only", "chat_roundtrip", "--json", str(out)])
    assert code == 0
    d = json.loads(out.read_text())
    assert d["ok"] and d["results"][0]["name"] == "chat_roundtrip"
    assert ev.main(["--only", "no_such_scenario"]) == 2


def test_xfail_strict_and_skip_count(capsys):
    from evals.scenarios import xfail

    async def broken(env):
        assert False, "still broken"

    async def fixed(env):
        pass

    async def skips(env):
        raise Skip("nope")
    broken.xfail = "K9"
    fixed.xfail = "K8"
    res = ev.run_all(timeout=5, scenarios=[broken, fixed, skips])
    got = {r["name"]: r["status"] for r in res}
    assert got == {"broken": "XFAIL", "fixed": "FAIL", "skips": "SKIP"}
    assert "K9" in res[0]["detail"] and "K8" in res[1]["detail"]
    assert xfail("K1")(skips).xfail == "K1"


def test_strict_makes_skip_fail(monkeypatch, capsys):
    import evals.scenarios as sc

    async def skips(env):
        raise Skip("module missing")
    monkeypatch.setattr(sc, "SCENARIOS", [skips])
    assert ev.main([]) == 0
    assert ev.main(["--strict"]) == 1
    out = capsys.readouterr().out
    assert "1 skipped: skips" in out and "no quality score" in out


def test_scenarios_fail_on_old_behaviour(monkeypatch):
    """Mutation checks: undo each protection and its scenario must FAIL."""
    from solus import phone as phone_mod, skillimport
    by = {f.__name__: f for f in __import__("evals.scenarios",
                                            fromlist=["x"]).SCENARIOS}
    # P1: coordinate tap before any screen was read goes through
    real = phone_mod.PhoneTools._tap

    async def blind(self, a):
        class R:                                   # pretend a snapshot exists
            elements = []
        if self.refs.last is None:
            self.refs.last = R()
        return await real(self, a)
    monkeypatch.setattr(phone_mod.PhoneTools, "_tap", blind)
    r = ev.run_all(scenarios=[by["own_number_text_needs_approval"]], timeout=5)[0]
    assert r["status"] == "FAIL", r
    monkeypatch.undo()
    # redirect hops are not re-resolved
    orig = skillimport.fetch_text

    async def lax(url, resolve=skillimport.resolve_public, send=skillimport._send):
        async def anyip(host):
            return "93.184.216.34"
        return await orig(url, anyip, send)
    monkeypatch.setattr(skillimport, "fetch_text", lax)
    r = ev.run_all(scenarios=[by["skill_import_redirect_hop_rechecked"]], timeout=5)[0]
    assert r["status"] == "FAIL", r
    monkeypatch.undo()
    # the classifier stops tiering at all. THIS USED TO PATCH risk.needs_ask,
    # which was the shell gate when the check was written and is now one term
    # of a four-term OR (prot or _net or _factor or needs_ask): a risky
    # network command still carded, the scenario still passed, and the check
    # could not fail for a long time without anyone noticing. Mutate the
    # classifier, which is what the scenario is about.
    from solus import risk, shellrun
    # ON A BOX THAT CANNOT PROVE ITS SANDBOX THE SCENARIO SKIPS (main 12-19):
    # its force-push rows are a network card, and there is no network card
    # there (12-16). It used to FAIL on that box with or without the mutation,
    # so these two checks were passing without testing anything. Say which
    # it is: a mutation that cannot be measured here is a named SKIP, never a
    # FAIL read as a catch.
    def _caught(r):
        if shellrun.network_needs_a_sandbox():
            return r["status"] == "SKIP" and "sandbox" in r["detail"]
        return r["status"] == "FAIL"
    real_classify = risk.classify_shell
    monkeypatch.setattr(risk, "classify_shell", lambda *a, **k: "low")
    r = ev.run_all(scenarios=[by["shell_risk_tiers"]], timeout=15)[0]
    assert _caught(r), r
    monkeypatch.setattr(risk, "classify_shell", real_classify)
    # and the card path removed outright, so this check never rests on one
    # term of that OR again: every ask answers itself
    from solus.agent import Solus

    async def yes(self, *a, **k):
        return True
    monkeypatch.setattr(Solus, "_ask_approval", yes)
    r = ev.run_all(scenarios=[by["shell_risk_tiers"]], timeout=15)[0]
    assert _caught(r), r
    monkeypatch.undo()
    # restart notices are dropped
    from solus.agent import Solus
    async def quiet(self):
        return None
    monkeypatch.setattr(Solus, "_boot_recovery", quiet)
    r = ev.run_all(scenarios=[by["restart_marks_running_tasks_and_tells_owner_once"]], timeout=5)[0]
    assert r["status"] == "FAIL", r
