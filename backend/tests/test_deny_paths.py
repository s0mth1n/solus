"""Filesystem deny rules, both directions: a place no tool may touch is
refused with its reason before any shell or file tool runs, and a
legitimate read of an unrelated file still works."""
import asyncio
import os

import pytest

from stick import deny, tools
from stick.config import Config
from stick.store import Store

HOME = os.path.expanduser("~")


def _cfg(tmp_path, deny_paths=None):
    return Config(telegram_token_env="T", allowed_users=[1], providers=[],
                  data_dir=str(tmp_path), deny_paths=deny_paths or [])


def _ctx(tmp_path, deny_paths=None):
    cfg = _cfg(tmp_path, deny_paths)
    return tools.ToolContext(cfg, Store(str(tmp_path)))


def test_ssh_is_refused_and_says_why():
    for path in ("~/.ssh/id_rsa", "~/.ssh", HOME + "/.ssh/authorized_keys",
                 "~/.ssh/*"):
        why = deny.refuse(path)
        assert why, path
        assert why.startswith("denied:"), why
        assert ".ssh" in why and "private keys" in why, why
        assert "nothing was" in why.lower(), why


def test_the_app_data_folder_databases_and_secrets_store_are_refused(tmp_path):
    cfg = _cfg(tmp_path)
    (tmp_path / "out").mkdir(exist_ok=True)
    for name, word in (("solus.db", "database"),
                       ("store.sqlite3", "database"),
                       ("solus.db-wal", "database"),
                       ("secrets.json", "secrets store"),
                       ("secrets.key", "secrets store"),
                       ("log.jsonl", "own log"),
                       ("config.yaml", "own config")):
        why = deny.refuse(str(tmp_path / name), cfg)
        assert why, name
        assert word in why, (name, why)


def test_the_agents_own_output_folder_still_works(tmp_path):
    cfg = _cfg(tmp_path)
    assert deny.refuse(str(tmp_path / "out" / "notes.txt"), cfg) is None
    assert deny.refuse(str(tmp_path / "out" / "w3" / "brief.pdf"), cfg) is None
    assert deny.refuse("/tmp/unrelated-report.txt", cfg) is None


def test_a_sibling_that_shares_a_name_prefix_is_not_inside(tmp_path):
    """A segment boundary, never a prefix: /data2 is not inside /data."""
    cfg = _cfg(tmp_path)
    sibling = str(tmp_path) + "2"
    os.makedirs(sibling, exist_ok=True)
    assert deny.refuse(os.path.join(sibling, "notes.txt"), cfg) is None


def test_a_symlink_into_a_denied_folder_is_refused(tmp_path):
    cfg = _cfg(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    link = out / "keys"
    os.symlink(os.path.join(HOME, ".ssh"), link)
    why = deny.refuse(str(link / "id_rsa"), cfg)
    assert why and "private keys" in why, why


def test_a_path_the_config_names_is_refused(tmp_path):
    vault_dir = tmp_path / "out" / "vault-keys"
    vault_dir.mkdir(parents=True)
    cfg = _cfg(tmp_path, deny_paths=[str(vault_dir)])
    why = deny.refuse(str(vault_dir / "k1.txt"), cfg)
    assert why and "config denies" in why, why
    # and the same list from the environment
    os.environ[deny.ENV_DENY] = str(vault_dir)
    try:
        assert deny.refuse(str(vault_dir / "k1.txt")) is not None
    finally:
        os.environ.pop(deny.ENV_DENY, None)


def test_a_shell_command_that_names_a_denied_place_is_refused(tmp_path):
    cfg = _cfg(tmp_path)
    for cmd in ("cat ~/.ssh/id_rsa",
                "cat $HOME/.ssh/id_rsa",
                "cat " + os.path.join(HOME, ".ssh", "id_rsa"),
                "cp ~/.ssh/id_ed25519 /tmp/x",
                "echo hi > ~/.ssh/authorized_keys",
                f"sqlite3 {tmp_path}/solus.db .dump",
                f"cat {tmp_path}/secrets.json"):
        why = deny.refuse_command(cmd, cfg)
        assert why and why.startswith("denied:"), (cmd, why)


def test_an_ordinary_shell_command_is_not_refused(tmp_path):
    cfg = _cfg(tmp_path)
    for cmd in ("cat /etc/hostname", "ls -la out", "python3 -c 'print(1)'",
                "echo hi > out/a.txt", "uname -a"):
        assert deny.refuse_command(cmd, cfg) is None, cmd


def test_a_file_tool_refuses_a_denied_path_and_reads_a_real_file(tmp_path):
    ctx = _ctx(tmp_path)
    (tmp_path / "out").mkdir(exist_ok=True)
    good = tmp_path / "out" / "notes.txt"
    good.write_text("the team met at 10:30 in Pune")

    out = asyncio.run(tools.run_tool("read_file", {"path": str(good)}, ctx))
    assert "Pune" in out, out

    bad = asyncio.run(tools.run_tool("read_file",
                                     {"path": str(tmp_path / "solus.db")},
                                     ctx))
    assert bad.startswith("denied:"), bad
    assert "database" in bad and "the team" not in bad, bad

    ssh = asyncio.run(tools.run_tool("read_file",
                                     {"path": "~/.ssh/id_rsa"}, ctx))
    assert ssh.startswith("denied:") and "private keys" in ssh, ssh

    listed = asyncio.run(tools.run_tool("list_files",
                                        {"path": str(tmp_path)}, ctx))
    assert listed.startswith("denied:"), listed


def test_a_shell_tool_refuses_before_it_runs(tmp_path):
    ctx = _ctx(tmp_path)
    out = asyncio.run(tools.run_tool("shell",
                                     {"command": "cat ~/.ssh/id_rsa"}, ctx))
    assert out.startswith("denied:"), out
    assert "private keys" in out and "root:" not in out, out


def test_the_config_the_app_was_started_with_is_refused(tmp_path):
    """config.load() records where it loaded from in _loaded_from. If deny does
    not read that name, the config is not on the list at all and only the
    sandbox stands between a tool and it."""
    cfg = _cfg(tmp_path)
    cfg._loaded_from = str(tmp_path / "config.yaml")
    why = deny.refuse(str(tmp_path / "config.yaml"), cfg)
    assert why and why.startswith("I will not read that file."), why
    assert "app's own credentials" in why, why
    # and the env file next to it, which the deploy puts there
    why = deny.refuse(str(tmp_path / "solus.env"), cfg)
    assert why and why.startswith("I will not read that file."), why


def test_a_tool_call_that_copies_the_config_is_refused(tmp_path):
    cfg = _cfg(tmp_path)
    cfg._loaded_from = str(tmp_path / "config.yaml")
    (tmp_path / "config.yaml").write_text("deployment: x\n")
    assert deny.check_call("shell", {"command": "cp %s /tmp/x" % (
        tmp_path / "config.yaml")}, cfg)


@pytest.mark.usefixtures("proven_sandbox")
def test_a_command_that_needs_the_network_is_refused_without_an_approval(tmp_path):
    """No network by first word: any injected line can start with curl, and
    with a command that can read the keys that is an exfiltration path. The
    network comes from an approval for that one call, and even then the command
    runs confined."""
    ctx = _ctx(tmp_path)
    out = asyncio.run(tools.run_tool("shell", {"command": "curl https://example.com"},
                                     ctx, None))
    assert out.startswith("I didn't run that"), out
    assert "network" in out and "approve" in out, out
    # the same call with the approval for it goes through the runner
    ctx.network_ok = True
    out2 = asyncio.run(tools.run_tool("shell", {"command": "curl https://example.com"},
                                      ctx, None))
    assert not out2.startswith("I didn't run that"), out2


def test_the_sandbox_switch_is_the_environment_not_the_file(tmp_path):
    """One switch. systemd loads the env and the installer writes it, so the env
    wins over the config file rather than the two disagreeing."""
    import os
    from stick import config as config_mod
    p = tmp_path / "c.yaml"
    p.write_text("deployment: x\ntelegram:\n  enabled: false\n  token_env: T\n"
                 "  allowed_users: [1]\npaths:\n  data: " + str(tmp_path) + "\n"
                 "limits:\n  workers: 1\n  shell_sandbox_required: false\n"
                 "services:\n  app_api: true\n  app_port: 8977\n"
                 "providers:\n  - name: n\n    base_url: https://x/v1\n"
                 "    api_key_env: NVIDIA_API_KEY\n    model: m\n")
    os.environ["NVIDIA_API_KEY"] = "sk-x"
    try:
        os.environ.pop("SOLUS_REQUIRE_SANDBOX", None)
        assert config_mod.load(str(p)).shell_sandbox_required is False
        os.environ["SOLUS_REQUIRE_SANDBOX"] = "1"
        assert config_mod.load(str(p)).shell_sandbox_required is True
    finally:
        os.environ.pop("SOLUS_REQUIRE_SANDBOX", None)


def test_the_apps_own_token_is_refused_without_a_cfg(tmp_path):
    """The 12-11 credential file, pinned where it broke (12-19).

    tools._private_guard was narrowed on 12-18 to deny.refuse's list, and that
    list did not name app_token - the very file the guard was built for. The
    second half matters as much: refuse() read the data root from cfg.data_dir
    alone, so a context with no cfg skipped the whole data-folder branch and
    answered None for every path under it. A guard that refuses everything
    would pass the first assert and be useless, so the neighbour that is NOT
    private is asserted readable in the same breath.
    """
    class Ctx:
        is_worker = True
        task_id = 7
        cfg = None                      # a context with no config at all

        def data_path(self, rel):
            return os.path.join(str(tmp_path), rel)

    ctx = Ctx()
    token = os.path.join(str(tmp_path), "app_token")
    why = tools._private_guard(ctx, token)
    assert why, "the app's own API token was readable"
    assert "token" in why.lower(), why
    assert tools._private_guard(
        ctx, os.path.join(str(tmp_path), "list.txt")) is None, (
        "a file beside the token that is not private was refused too, so the "
        "guard proves nothing about the token")
