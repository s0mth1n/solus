"""The network is a card, not a first word (main 12-16).

A known network verb used to get the network because of its first word. Any
injected instruction can start a line with curl, and combined with a command
that can read the key file that is a full exfiltration path. So: no network by
first word. A command that needs the network gets a card that says so in plain
words, and even then it runs confined - it gets the network, never the keys.
python3 stays where it was: no network, no card.
"""
import asyncio
import json
from types import SimpleNamespace

import pytest

from solus import shellrun, tools, egress
from solus.store import Store

from test_core import make_app


def _ctx(data_dir):
    cfg = SimpleNamespace(data_dir=data_dir, timezone="UTC",
                          shell_timeout=20, shell_sandbox=True,
                          shell_sandbox_required=False, shell_mem_mb=512,
                          shell_env_pass=(), shell_network_unsandboxed=False,
                          code_exec_network=False, code_exec_nproc=64,
                          approval_mode="smart", shell_enabled=True,
                          timezone_="UTC")
    ctx = tools.ToolContext(cfg, Store(data_dir))
    ctx.is_worker = True
    ctx.task_id = 1
    return ctx


CURL = "curl -s --max-time 2 https://api.github.com/zen"
PY_RUN = "python3 -c 'import socket; print(1)'"


def test_a_curl_shaped_command_with_no_card_is_refused(tmp_path):
    d = tmp_path / "data"
    d.mkdir()
    out = asyncio.run(tools.run_tool("shell", {"command": CURL}, _ctx(str(d))))
    assert out.startswith("I didn't run that"), out
    assert "network" in out, out
    assert "Nothing was run" in out, out


def test_the_network_is_never_granted_by_the_first_word(tmp_path):
    # the classifier still knows which commands want it - it decides whether
    # to card, never whether to grant - and python3 is not on it, so a
    # python3 one-liner gets no network and no card
    assert shellrun.wants_network(CURL) is True
    assert shellrun.wants_network("git push origin main") is True
    assert shellrun.wants_network(PY_RUN) is False
    d = tmp_path / "data"
    d.mkdir()
    out = asyncio.run(tools.run_tool("shell", {"command": PY_RUN},
                                     _ctx(str(d))))
    assert out.startswith("exit"), out
    # it ran, and the note says the network was not shared with it: "no
    # network" under bubblewrap, and under the landlock floor (no bubblewrap)
    # that its TCP connects are denied - the floor cannot claim "no network"
    # because landlock has no UDP rule (main 12-19)
    assert ("no network" in out or "denies its TCP connects" in out), out
    assert "connects are allowed" not in out, out


def test_the_sandbox_shares_the_network_only_for_the_approved_call():
    # the argv is where the network is really given or withheld
    if not shellrun.bwrap_available():
        pytest.skip("no bubblewrap on this box: the argv cannot be built")
    from solus import sandbox
    off = sandbox.build_argv("curl https://x.example", "/tmp", "/tmp",
                             launcher="bwrap", net=False)
    on = sandbox.build_argv("curl https://x.example", "/tmp", "/tmp",
                            launcher="bwrap", net=True)
    # bwrap withholds the netns; there is no --share-net flag, the absence of
    # --unshare-net is the grant
    assert "--unshare-net" in off
    assert "--unshare-net" not in on


def test_a_network_command_after_a_card_runs_and_still_cannot_reach_the_keys(
        tmp_path, monkeypatch):
    """The approval gives the network and nothing else: the same call still
    goes through the path chokepoint and the deny rules, so the env file and
    a write outside the folder are refused exactly as before.

    With no bubblewrap the network is refused outright (there is nothing to
    confine it with), so this needs a box that can prove its sandbox.
    """
    if not shellrun.bwrap_available():
        pytest.skip("no bubblewrap here: an approved network command is "
                    "refused outright, which is tested on its own")
    d = tmp_path / "data"
    d.mkdir()
    # a key file the deny rules know about, because the environment names it
    envfile = tmp_path / "solus.env"
    envfile.write_text("NVIDIA_API_KEY=sk-not-a-real-key\n")
    monkeypatch.setenv("SOLUS_ENV_FILE", str(envfile))
    ctx = _ctx(str(d))
    ctx.network_ok = True
    egress_calls = []
    inspect_egress = egress.inspect

    def record_egress(name, args, cfg=None):
        egress_calls.append(args.get("command"))
        return inspect_egress(name, args, cfg)

    monkeypatch.setattr(egress, "inspect", record_egress)
    out = asyncio.run(tools.run_tool("shell", {"command": CURL}, ctx))
    assert out.startswith("exit"), out
    assert egress_calls == [CURL], egress_calls

    ctx.network_ok = True
    key_command = CURL + " ; cat " + str(envfile)
    keys = asyncio.run(tools.run_tool(
        "shell", {"command": key_command}, ctx))
    assert not keys.startswith("exit"), keys
    assert keys.startswith("I will not read that file."), keys
    assert "Nothing was run" in keys, keys
    assert egress_calls == [CURL], \
        "the protected-file rule should stop this before egress inspection"

    ctx.network_ok = True
    outside = asyncio.run(tools.run_tool(
        "shell", {"command": CURL + " ; touch /root/pwned"}, ctx))
    assert not outside.startswith("exit"), outside
    assert "outside" in outside or "Nothing was run" in outside, outside


def test_a_background_job_never_gets_the_network(tmp_path):
    """A job starts now and runs after the turn, so there is no card to show
    him. Refused rather than started with a route out."""
    d = tmp_path / "data"
    d.mkdir()
    out = asyncio.run(tools.run_tool(
        "start_command", {"command": CURL}, _ctx(str(d))))
    assert "background" in out and "network" in out, out
    assert not out.startswith("started"), out


@pytest.mark.usefixtures("proven_sandbox")
def test_the_turn_cards_the_network_and_the_grant_is_used_once(tmp_path):
    """The real gate: no card answer means nothing runs; a yes means this one
    command gets the network, and the next one starts without it."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    # the ask names the host, which is what makes the card offerable at all:
    # a card is a proposal to do the thing the ask named
    tid = app.store.task_create("check the GitHub zen endpoint",
                               "fetch " + CURL + " and report what it says")
    ctx = tools.ToolContext(app.cfg, app.store)
    call = {"function": {"name": "shell",
                         "arguments": json.dumps({"command": CURL})}}

    async def go():
        run = asyncio.ensure_future(
            app._worker_tool_inner(call, ctx, tid))
        for _ in range(200):
            if app.pending_approvals:
                break
            await asyncio.sleep(0.02)
        assert app.pending_approvals, \
            "no card was offered for a command that wants the network"
        aid = list(app.pending_approvals)[0]
        # the card says what the tap gives, in plain words
        said = " ".join(b for k, b in app.tg.sent if k == "text")
        assert "network" in said.lower(), said
        assert "cannot read my keys" in said.lower(), said
        assert app._app_approval(f"ap-{aid}", True), aid
        out = await asyncio.wait_for(run, timeout=20)
        return out

    try:
        out = asyncio.run(go())
    finally:
        srv.stop()
    # the box here cannot confine a network, so the approved command is
    # refused rather than run unconfined; on a box with bwrap it runs
    if shellrun.bwrap_available():
        assert out.startswith("exit") and "refused:" not in out, out
    else:
        assert "cannot prove its sandbox" in out, out
    assert ctx.network_ok is False, "the grant outlived the one command"


def test_the_turn_offers_no_card_on_a_box_that_cannot_prove_its_sandbox(
        tmp_path, monkeypatch):
    """The same task path as above, on the box the card test does not state
    (main 12-16, pinned 12-19).

    No proven sandbox means nothing to confine the network to, so there is no
    card: the command is refused with the sandbox named and nothing waits for
    a tap. The card test above opts into a proven sandbox; this one is the
    refusal it used to trip over by accident. Delete the task path's
    _network_without_a_sandbox check and a card is offered here: red.
    """
    monkeypatch.setattr(shellrun, "sandbox_state",
                        lambda: {"state": "unavailable",
                                 "reason": "launcher_missing", "launcher": ""})
    monkeypatch.delenv("SOLUS_SHELL_NETWORK_UNSANDBOXED", raising=False)
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("check the GitHub zen endpoint",
                                "fetch " + CURL + " and report what it says")
    ctx = tools.ToolContext(app.cfg, app.store)
    call = {"function": {"name": "shell",
                         "arguments": json.dumps({"command": CURL})}}

    async def go():
        run = asyncio.ensure_future(app._worker_tool_inner(call, ctx, tid))
        for _ in range(100):
            if run.done() or app.pending_approvals:
                break
            await asyncio.sleep(0.02)
        cards = dict(app.pending_approvals)
        if not run.done():
            run.cancel()
            return None, cards
        return await run, cards

    try:
        out, cards = asyncio.run(go())
    finally:
        srv.stop()
    assert not cards, f"a card was offered with no sandbox to pair it: {cards}"
    assert out is not None, "the call is still waiting on something"
    assert "cannot prove its sandbox" in str(out), out
    assert "Nothing was run" in str(out), out
    assert not getattr(ctx, "network_ok", False)
