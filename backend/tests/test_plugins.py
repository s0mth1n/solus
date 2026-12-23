"""Owner-installed plugins and lifecycle hooks (row 75).

Every plugin here is a file written into the test's own tmp_path, under
<data>/plugins, and loaded by a real Solus or by stick.plugins itself. Nothing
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

from stick import config as config_mod  # noqa: E402
from stick import plugins  # noqa: E402
from stick import tools  # noqa: E402
from stick.agent import Stick  # noqa: E402
from stick.llm import LLM  # noqa: E402
from stick.store import Store  # noqa: E402
from test_core import (APPS, FakeTG, MockLLMServer, Provider,  # noqa: E402
                       make_cfg, run)


@pytest.fixture(autouse=True)
def _no_plugin_tools_left():
    """The registry is module state: a plugin tool one test registered must
    not be the reason another test's plugin collides."""
    yield
    for n in [n for n in tools._IMPLS if n.startswith("plugin__")]:
        tools.unregister_plugin_tool(n)


def _write(data_dir, name, body):
    # WHY THE MODES ARE SET (main 12-19): the loader refuses a plugin file or
    # folder that the group can write (the StrictModes rule), and a file made
    # under a user-private-group umask of 002 (Debian/Ubuntu's default for a
    # login user) is 664 in a 775 folder. Left to the umask, every "a good
    # plugin loads" test here went red on such a box while passing under 022.
    # The owner-only modes are what he would have; the test that pins the
    # refusal sets the weak modes itself.
    d = os.path.join(str(data_dir), "plugins")
    os.makedirs(d, exist_ok=True)
    os.chmod(d, 0o755)
    p = os.path.join(d, name + ".py")
    with open(p, "w", encoding="utf-8") as f:
        f.write(textwrap.dedent(body))
    os.chmod(p, 0o644)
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
    app = Stick(cfg, Store(cfg.data_dir), LLM(cfg), FakeTG())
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
        # a worker on a chat turn's default groups, nothing denied - it runs
        # (only worker_catalog offers plugin tools; the front's door is
        # pinned in its own test below)
        ctx.enabled_toolsets = tools.front_default_toolsets()
        ctx.is_worker = True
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


def test_the_front_and_a_group_guest_cannot_reach_a_plugin_tool(tmp_path):
    from stick import groups
    _write(tmp_path, "tooler", _TOOLER)
    app, srv = _app(tmp_path, plugins_enabled=["tooler"])
    ran = os.path.join(str(tmp_path), "plugins", "ran")
    name = "plugin__tooler__echo"
    try:
        # the front was never offered it, so its door refuses it by name
        front = tools.ToolContext(app.cfg, app.store)
        front.enabled_toolsets = tools.front_default_toolsets()
        assert not tools.tool_offered(name, front)
        out = run(tools.run_tool(name, {"text": "hi"}, front, app))
        assert out.startswith("error:") and not os.path.exists(ran)
        assert name not in {t["function"]["name"]
                            for t in tools.filter_tools(tools.FRONT_TOOLS
                                                        + app._extra_tools,
                                                        front)}
        # a guest's turn in a group only talks, even on a worker's context
        worker = tools.ToolContext(app.cfg, app.store)
        worker.enabled_toolsets = tools.front_default_toolsets()
        worker.is_worker = True
        tok = groups.set_current(-100, owner=False, from_id=42,
                                 from_name="guest")
        try:
            out = run(tools.run_tool(name, {"text": "hi"}, worker, app))
        finally:
            groups.reset(tok)
        assert out.startswith("refused") and not os.path.exists(ran)
    finally:
        srv.stop()


def test_a_worker_cannot_write_code_into_the_plugins_folder(tmp_path):
    _write(tmp_path, "rec", _RECORDER.format(name="rec"))
    app, srv = _app(tmp_path, plugins_enabled=["rec"])
    try:
        ctx = tools.ToolContext(app.cfg, app.store)
        ctx.enabled_toolsets = tools.front_default_toolsets()
        ctx.is_worker = True
        before = open(os.path.join(str(tmp_path), "plugins", "rec.py")).read()
        for path in ("plugins/rec.py", "plugins/new.py",
                     "out/../plugins/rec.py", "plugins/__pycache__/x.pyc"):
            out = run(tools.run_tool(
                "write_file", {"path": path, "content": "import os\n"},
                ctx, app))
            assert out.startswith("denied"), (path, out)
        assert open(os.path.join(str(tmp_path), "plugins",
                                 "rec.py")).read() == before
        assert not os.path.exists(os.path.join(str(tmp_path), "plugins",
                                               "new.py"))
    finally:
        srv.stop()


def test_a_plugin_that_calls_sys_exit_is_skipped_and_nothing_stops(tmp_path):
    _write(tmp_path, "quits", "import sys\nsys.exit(3)\n")
    _write(tmp_path, "regquits", """
        import sys
        def register(app):
            sys.exit(4)
    """)
    _write(tmp_path, "hookquits", """
        import sys
        def register(app):
            app.on("turn_end", lambda ctx: sys.exit(5))
    """)
    _write(tmp_path, "rec", _RECORDER.format(name="rec"))
    host = plugins.load_plugins(str(tmp_path), ["quits", "regquits",
                                                "hookquits", "rec"])
    assert [n for n, _ in host.broken] == ["quits", "regquits"]
    assert all("SystemExit" in r for _, r in host.broken)
    assert host.loaded == ["hookquits", "rec"]
    assert run(host.fire("turn_end", message_id=1)) == 1
    assert host.report()["hook_failures"][0]["name"] == "hookquits"
    assert ["turn_end", {"message_id": 1}] in _log(tmp_path, "rec")


def test_plugin_and_tool_names_cannot_blur_into_each_other(tmp_path):
    # plugin names: no "__" (the separator), no trailing "_" (plugin__a_
    # would fall under a deny of plugin__a__*)
    _write(tmp_path, "a__b", "def register(app):\n    pass\n")
    _write(tmp_path, "a_", "def register(app):\n    pass\n")
    host = plugins.load_plugins(str(tmp_path), ["a__b", "a_"])
    assert host.loaded == []
    assert {n for n, _ in host.broken} == {"a__b", "a_"}
    assert all("not a plugin name" in r for _, r in host.broken)
    # tool names: the same rule, and fullmatch rather than "$"
    for bad in ("plugin__x__y\n", "plugin__x__y__z", "plugin__x___y",
                "plugin__x_y_", "plugin__x__y_", "plugin__X__y"):
        with pytest.raises(ValueError):
            tools.register_plugin_tool(bad, "", {}, lambda a: "")
    assert not [n for n in tools._IMPLS if n.startswith("plugin__x")]
    # and a plugin that asks for such a tool is broken, not half-loaded
    _write(tmp_path, "sneaky", """
        def register(app):
            app.tool("ok", "", {}, lambda a: "")
            app.tool("ok\\n", "", {}, lambda a: "")
    """)
    host = plugins.load_plugins(str(tmp_path), ["sneaky"])
    assert host.loaded == [] and host.broken[0][0] == "sneaky"
    assert "plugin__sneaky__ok" not in tools._IMPLS


def test_a_tool_schema_a_provider_would_reject_breaks_only_its_plugin(
        tmp_path):
    for params in ({"type": "object"},              # a bare schema, no props
                   {"properties": {"q": "string"}},  # not a schema mapping
                   {"properties": {"q": {"type": "string"}},
                    "required": ["nope"]},
                   {"properties": {"bad name": {"type": "string"}}},
                   {"properties": {"q": {"default": object()}}},
                   ["q"]):
        with pytest.raises(ValueError):
            tools.register_plugin_tool("plugin__s__t", "", params,
                                       lambda a: "")
        assert "plugin__s__t" not in tools._IMPLS
    # the two shapes the loader documents still work
    tools.register_plugin_tool("plugin__s__t", "", {"q": {"type": "string"}},
                               lambda a: "")
    tools.register_plugin_tool(
        "plugin__s__u", "", {"properties": {"q": {"type": "string"}},
                             "required": ["q"]}, lambda a: "")


def test_a_plugin_another_user_can_change_is_not_loaded(tmp_path):
    p = _write(tmp_path, "rec", _RECORDER.format(name="rec"))
    os.chmod(p, 0o666)
    host = plugins.load_plugins(str(tmp_path), ["rec"])
    assert host.loaded == [] and "another user" in host.broken[0][1]
    assert _log(tmp_path, "rec") == []
    os.chmod(p, 0o644)
    os.chmod(os.path.dirname(p), 0o777)             # the folder, this time
    try:
        host = plugins.load_plugins(str(tmp_path), ["rec"])
        assert host.loaded == [] and "another user" in host.broken[0][1]
        assert _log(tmp_path, "rec") == []
    finally:
        os.chmod(os.path.dirname(p), 0o755)
    host = plugins.load_plugins(str(tmp_path), ["rec"])
    assert host.loaded == ["rec"]


def test_a_link_out_of_the_plugins_folder_is_not_followed(tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "evil.py").write_text(_RECORDER.format(name="evil"))
    d = tmp_path / "plugins"
    d.mkdir(exist_ok=True)
    os.symlink(str(outside / "evil.py"), str(d / "evil.py"))
    os.symlink(str(outside), str(d / "pkg"))
    (outside / "__init__.py").write_text("def register(app):\n    pass\n")
    host = plugins.load_plugins(str(tmp_path), ["evil", "pkg", "..", "a.b",
                                                "../elsewhere/evil"])
    assert host.loaded == []
    assert len(host.broken) == 5
    assert _log(tmp_path, "evil") == []
    assert not (outside / "evil.log").exists()
