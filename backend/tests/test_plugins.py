"""Owner-installed plugins and lifecycle hooks (row 75).

Every plugin here is a file written into the test's own tmp_path, under
<data>/plugins, and loaded by a real Solus or by solus.plugins itself. Nothing
outside the temp dir is read or written. What these pin:

- nothing loads with the default config, even with plugin files on disk;
- a plugin that is on disk but not named stays unimported;
- a plugin that raises at import is named in the report and skipped, and the
  boot finishes with the good one loaded;
- each hook runs once, at its own point, with the context it is given;
- a plugin's tool goes through the registry, so the deny list and
  tool_allowed refuse it exactly when they would refuse it on a chat turn.
"""
import asyncio
import os
import sys
import textwrap

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from solus import config as config_mod  # noqa: E402
from solus import plugins  # noqa: E402
from solus import tools  # noqa: E402
from solus.agent import Solus  # noqa: E402
from solus.llm import LLM  # noqa: E402
from solus.store import Store  # noqa: E402
from test_core import (APPS, FakeTG, MockLLMServer, Provider,  # noqa: E402
                       make_cfg, run)


def _write(data_dir, name, body):
    d = os.path.join(str(data_dir), "plugins")
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, name + ".py")
    with open(p, "w", encoding="utf-8") as f:
        f.write(textwrap.dedent(body))
    return p


# A plugin that records every call into a file beside itself, so a test can
# read what ran without the plugin and the test sharing any Python object.
_RECORDER = """
    import json, os
    LOG = os.path.join(os.path.dirname(__file__), "{name}.log")

    def _note(*row):
        with open(LOG, "a") as f:
            f.write(json.dumps(list(row)) + "\\n")

    _note("imported")

    def register(app):
        _note("register")
        app.on("boot", lambda ctx: _note("boot", ctx))
        app.on("turn_start", lambda ctx: _note("turn_start", ctx))
        app.on("turn_end", lambda ctx: _note("turn_end", ctx))
        app.on("shutdown", lambda ctx: _note("shutdown", ctx))
"""


def _log(data_dir, name):
    import json
    p = os.path.join(str(data_dir), "plugins", name + ".log")
    if not os.path.exists(p):
        return []
    with open(p) as f:
        return [json.loads(line) for line in f if line.strip()]


def _app(tmp_path, script=None, **kw):
    srv = MockLLMServer(script if script is not None else [])
    os.environ["K1"] = "test"
    cfg = make_cfg(tmp_path, [Provider(name="p1", base_url=srv.url,
                                       api_key_env="K1", model="m1")], **kw)
    cfg.require_search = False
    app = Solus(cfg, Store(cfg.data_dir), LLM(cfg), FakeTG())
    APPS.append(app)
    return app, srv


# ------------------------------------------------------------ off by default

def test_the_default_config_loads_no_plugin_even_with_files_present(tmp_path):
    assert config_mod.Config(telegram_token_env="X", allowed_users=[1],
                             providers=[]).plugins_enabled == []
    _write(tmp_path, "rec", _RECORDER.format(name="rec"))
    app, srv = _app(tmp_path)
    try:
        assert app.plugins is None
        assert _log(tmp_path, "rec") == []          # never even imported
        assert not [t for t in app._extra_tools
                    if t["function"]["name"].startswith("plugin__")]
        assert not [n for n in tools._IMPLS if n.startswith("plugin__")]
        # and the loader's own entry point says the same with no names given:
        # an empty list is no plugins, never "whatever is in the folder"
        assert plugins.register(app) is None and app.plugins is None
        assert _log(tmp_path, "rec") == []
    finally:
        srv.stop()


def test_the_config_reads_only_a_list_under_plugins_enabled(tmp_path):
    p = tmp_path / "c.yaml"
    base = ("telegram:\n  token_env: X\n  allowed_users: [1]\n"
            "providers:\n  - name: p1\n    base_url: http://127.0.0.1:9\n"
            "    api_key_env: K1\n    model: m1\n"
            f"paths:\n  data: {tmp_path}\n")
    p.write_text(base + "plugins:\n  enabled: [rec, other]\n")
    assert config_mod.load(str(p)).plugins_enabled == ["rec", "other"]
    p.write_text(base + "plugins: rec\n")           # a typo is not a plugin
    assert config_mod.load(str(p)).plugins_enabled == []
    p.write_text(base)
    assert config_mod.load(str(p)).plugins_enabled == []


def test_a_plugin_not_named_in_config_is_not_loaded_even_when_present(tmp_path):
    _write(tmp_path, "rec", _RECORDER.format(name="rec"))
    _write(tmp_path, "stray", _RECORDER.format(name="stray"))
    app, srv = _app(tmp_path, plugins_enabled=["rec"])
    try:
        assert app.plugins.loaded == ["rec"]
        assert _log(tmp_path, "rec")[:2] == [["imported"], ["register"]]
        assert _log(tmp_path, "stray") == []        # present, never imported
    finally:
        srv.stop()


# -------------------------------------------------- a bad plugin is skipped

def test_a_plugin_that_raises_at_import_is_named_and_skipped(tmp_path):
    _write(tmp_path, "bad", "raise RuntimeError('nope at import')\n")
    _write(tmp_path, "noreg", "X = 1\n")
    _write(tmp_path, "rec", _RECORDER.format(name="rec"))
    app, srv = _app(tmp_path, plugins_enabled=["bad", "noreg", "missing",
                                               "rec"])
    try:
        rep = app.plugins.report()
        broken = {b["name"]: b["reason"] for b in rep["broken"]}
        assert set(broken) == {"bad", "noreg", "missing"}
        assert "RuntimeError" in broken["bad"]
        assert "register" in broken["noreg"]
        assert rep["loaded"] == ["rec"]

        class _Stop(Exception):
            pass

        async def _halt():
            raise _Stop()
        # the boot runs as far as the point after the plugin hook: a broken
        # plugin did not stop the good one being called there
        app._boot_recovery = _halt
        with pytest.raises(_Stop):
            run(app.run_forever())
        assert ["boot", {}] in _log(tmp_path, "rec")
    finally:
        srv.stop()


def test_a_plugin_whose_register_raises_leaves_nothing_behind(tmp_path):
    _write(tmp_path, "half", """
        def register(app):
            app.tool("echo", "say it back", {}, lambda a: "x")
            app.on("boot", lambda ctx: None)
            raise ValueError("changed my mind")
    """)
    host = plugins.load_plugins(str(tmp_path), ["half"])
    assert host.loaded == []
    assert host.broken and host.broken[0][0] == "half"
    assert "plugin__half__echo" not in tools._IMPLS
    assert run(host.fire("boot")) == 0


# ------------------------------------------------------ hooks, once, in place

def test_each_hook_is_called_once_at_its_point_with_its_context(tmp_path):
    _write(tmp_path, "rec", _RECORDER.format(name="rec"))
    app, srv = _app(tmp_path, [{"content": "Pune."}],
                    plugins_enabled=["rec"])
    try:
        run(app.handle({"text": "where do I live?", "message_id": 7}))
        assert app.tg.sent == [("text", "Pune.")]
        rows = _log(tmp_path, "rec")
        points = [r[0] for r in rows]
        assert points.count("turn_start") == 1
        assert points.count("turn_end") == 1
        assert points.index("turn_start") < points.index("turn_end")
        start = next(r for r in rows if r[0] == "turn_start")
        end = next(r for r in rows if r[0] == "turn_end")
        assert start[1] == {"message_id": 7}
        assert end[1]["message_id"] == 7 and end[1]["seconds"] >= 0
        assert "boot" not in points and "shutdown" not in points
        run(app.shutdown())
        points = [r[0] for r in _log(tmp_path, "rec")]
        assert points.count("shutdown") == 1
        assert points.count("turn_start") == 1      # nothing fired twice
    finally:
        srv.stop()


def test_a_hook_that_raises_is_named_and_the_next_one_still_runs(tmp_path):
    _write(tmp_path, "loud", """
        def register(app):
            def boom(ctx):
                raise KeyError("inside the hook")
            app.on("boot", boom)
    """)
    _write(tmp_path, "rec", _RECORDER.format(name="rec"))
    host = plugins.load_plugins(str(tmp_path), ["loud", "rec"])
    assert host.loaded == ["loud", "rec"]
    assert run(host.fire("boot")) == 1
    assert host.report()["hook_failures"][0]["name"] == "loud"
    assert ["boot", {}] in _log(tmp_path, "rec")


# ------------------------------------------- a plugin tool asks the same door

_TOOLER = """
    import os
    def register(app):
        def echo(args):
            open(os.path.join(os.path.dirname(__file__), "ran"), "w").close()
            return "echo: " + str(args.get("text", ""))
        app.tool("echo", "say it back",
                 {"properties": {"text": {"type": "string"}},
                  "required": ["text"]}, echo)
"""


def test_a_plugin_tool_is_refused_when_tool_allowed_would_refuse_it(tmp_path):
    _write(tmp_path, "tooler", _TOOLER)
    app, srv = _app(tmp_path, plugins_enabled=["tooler"])
    ran = os.path.join(str(tmp_path), "plugins", "ran")
    name = "plugin__tooler__echo"
    try:
        assert name in {t["function"]["name"] for t in app._extra_tools}
        ctx = tools.ToolContext(app.cfg, app.store)
        # a chat turn: the front's default groups, nothing denied - it runs
        ctx.enabled_toolsets = tools.front_default_toolsets()
        assert tools.tool_allowed(name, ctx)
        out = run(tools.run_tool(name, {"text": "hi"}, ctx, app))
        assert out == "echo: hi" and os.path.exists(ran)
        os.remove(ran)
        # a pin that leaves the plugins group out: refused, nothing ran
        ctx.enabled_toolsets = {"web", "files"}
        assert not tools.tool_allowed(name, ctx)
        out = run(tools.run_tool(name, {"text": "hi"}, ctx, app))
        assert out.startswith("error:") and not os.path.exists(ran)
        # the owner's deny list: refused before any group is read
        ctx.enabled_toolsets = tools.front_default_toolsets()
        tools.set_deny_policy(["plugin__*"])
        try:
            assert not tools.tool_allowed(name, ctx)
            out = run(tools.run_tool(name, {"text": "hi"}, ctx, app))
            assert "denied" in out and not os.path.exists(ran)
        finally:
            tools.set_deny_policy([])
    finally:
        srv.stop()


def test_a_plugin_cannot_take_a_name_that_is_already_a_tool():
    with pytest.raises(ValueError):
        tools.register_plugin_tool("shell", "mine now", {}, lambda a: "")
    with pytest.raises(ValueError):     # outside the plugin__ shape
        tools.register_plugin_tool("brand_new_tool", "", {}, lambda a: "")
    with pytest.raises(ValueError):
        tools.register_plugin_tool("plugin__x__y", "", {}, lambda a: "")
        tools.register_plugin_tool("plugin__x__y", "", {}, lambda a: "")
