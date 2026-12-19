"""Owner-installed plugins and lifecycle hooks (row 75).

The in-repo modules already share one shape: dream.py, hooks.py, goals.py and
the rest end with `def register(app)` and agent._wire_modules calls it. This
file lets the same shape come from outside the tree, and nothing else:

- A plugin lives at <data>/plugins/<name>.py or <data>/plugins/<name>/
  __init__.py. Never in the repo, and NEVER loaded because it is there: only a
  name listed under plugins.enabled in the config is imported. With the
  default config this module is not even imported (agent._wire_modules checks
  the list first), so nothing is constructed and nothing runs.
- Its register(app) gets a PluginApp, not the agent. On it a plugin can ask
  for a hook (boot, turn_start, turn_end, shutdown) and register a tool. That
  is the whole surface.
- A plugin that fails to import, has no register(app), or raises inside it is
  reported by name with the reason and skipped, and the boot goes on - the
  rule tools.scan_skills already follows for a broken skill. Nothing from a
  broken plugin is committed: a hook or tool asked for before the raise is
  dropped with the rest.
- A hook that raises or overruns HOOK_TIMEOUT is reported by name and point,
  and the other plugins' hooks at that point still run. A hook never stops a
  boot, a turn or a shutdown.
- A tool goes through tools.register_plugin_tool, so its name is always
  plugin__<plugin>__<tool>, it is in the "plugins" group, and run_tool asks the
  owner's deny list and tool_allowed about it exactly as it asks about shell.
  A plugin cannot take a built-in name or widen what a turn may run.

WHAT THIS DOES NOT DO: a plugin is ordinary Python in this process. Handing it
a narrow PluginApp means the sanctioned route to authority is the registry, but
in-process code can import socket or subprocess on its own, and nothing here
can stop that - the bubblewrap profile confines tool runs, not the agent
process. That is why the switch is a list of names he writes himself and not a
directory scan.
"""
from __future__ import annotations

import asyncio
import importlib.util
import os
import re
import sys

HOOKS = ("boot", "turn_start", "turn_end", "shutdown")
HOOK_TIMEOUT = 10.0
_NAME = re.compile(r"^[a-z][a-z0-9_]{0,31}$")


def plugins_dir(data_dir: str) -> str:
    """Where plugins live: under the data dir, beside the store."""
    return os.path.join(data_dir, "plugins")


class PluginApp:
    """What a plugin's register(app) is handed. Requests are collected here
    and only committed once register returns without raising."""

    def __init__(self, name: str, trace=None):
        self.name = name
        self._trace = trace
        self._hooks: list = []
        self._tools: list = []

    def on(self, point: str, fn) -> None:
        """Ask to be called at a lifecycle point."""
        if point not in HOOKS:
            raise ValueError(f"no hook point {point!r}; the points are "
                             + ", ".join(HOOKS))
        if not callable(fn):
            raise ValueError(f"the {point} hook is not callable")
        self._hooks.append((point, fn))

    def tool(self, name: str, description: str, parameters: dict, fn) -> str:
        """Ask for a tool. Returns the name the model will see."""
        full = f"plugin__{self.name}__{name}"
        self._tools.append((full, description, parameters, fn))
        return full

    def trace(self, event: str, **kw) -> None:
        if self._trace is not None:
            try:
                self._trace("plugin_" + str(event)[:40], plugin=self.name, **kw)
            except Exception:       # noqa: BLE001 - a trace never fails a plugin
                pass


def _source(base: str, name: str):
    """(path, is_package) for an enabled name, or (None, reason)."""
    real_base = os.path.realpath(base)
    for path, pkg in ((os.path.join(base, name + ".py"), False),
                      (os.path.join(base, name, "__init__.py"), True)):
        if not os.path.isfile(path):
            continue
        # a link that leads out of the plugins dir is not a plugin he put there
        if not os.path.realpath(path).startswith(real_base + os.sep):
            return None, "its file is outside the plugins folder"
        return path, pkg
    return None, "no such file in the plugins folder"


def _import(name: str, path: str, pkg: bool):
    modname = f"solus_plugin_{name}"
    spec = importlib.util.spec_from_file_location(
        modname, path,
        submodule_search_locations=[os.path.dirname(path)] if pkg else None)
    if spec is None or spec.loader is None:
        raise ImportError("cannot be imported")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[modname] = mod
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        sys.modules.pop(modname, None)
        raise
    return mod


class PluginHost:
    """The plugins this process loaded, their hooks, tools and report."""

    def __init__(self, trace=None):
        self._trace = trace
        self.loaded: list = []
        self.broken: list = []          # (name, reason)
        self.hook_failures: list = []   # (name, point, reason)
        self._hooks: dict = {p: [] for p in HOOKS}
        self._schemas: list = []

    def _say(self, event: str, **kw) -> None:
        if self._trace is not None:
            try:
                self._trace(event, **kw)
            except Exception:       # noqa: BLE001
                pass

    def _break(self, name: str, reason: str) -> None:
        self.broken.append((name, reason))
        self._say("plugin_broken", plugin=name, reason=reason[:200])

    def load(self, data_dir: str, names) -> "PluginHost":
        from . import tools as _tools
        base = plugins_dir(data_dir)
        seen = set()
        for raw in names or ():
            name = str(raw).strip()
            if name in seen:
                continue
            seen.add(name)
            if not _NAME.match(name):
                self._break(name, "not a plugin name (lower-case letters, "
                                  "digits and _ only)")
                continue
            path, pkg = _source(base, name)
            if path is None:
                self._break(name, pkg)      # pkg carries the reason here
                continue
            try:
                mod = _import(name, path, pkg)
            except Exception as e:      # noqa: BLE001 - a bad plugin is skipped
                self._break(name, f"failed to import: {type(e).__name__}: "
                                  f"{str(e)[:120]}")
                continue
            reg = getattr(mod, "register", None)
            if not callable(reg):
                self._break(name, "has no register(app)")
                continue
            app = PluginApp(name, self._trace)
            try:
                reg(app)
            except Exception as e:      # noqa: BLE001
                self._break(name, f"register(app) raised {type(e).__name__}: "
                                  f"{str(e)[:120]}")
                continue
            # tools first, all or none: a plugin whose second tool collides
            # leaves no half of itself behind
            schemas, done = [], []
            try:
                for full, desc, params, fn in app._tools:
                    schemas.append(_tools.register_plugin_tool(
                        full, desc, params, fn))
                    done.append(full)
            except Exception as e:      # noqa: BLE001
                for full in done:
                    _tools._IMPLS.pop(full, None)
                self._break(name, f"a tool was refused: {str(e)[:160]}")
                continue
            self._schemas += schemas
            for point, fn in app._hooks:
                self._hooks[point].append((name, fn))
            self.loaded.append(name)
        self._say("plugins_loaded", loaded=list(self.loaded),
                  broken=[n for n, _ in self.broken])
        return self

    def tool_schemas(self) -> list:
        return list(self._schemas)

    async def fire(self, point: str, **info) -> int:
        """Call every hook at this point once, in load order. Returns how
        many ran cleanly. Never raises an ordinary exception."""
        ok = 0
        for name, fn in list(self._hooks.get(point, ())):
            try:
                out = fn(dict(info))
                if asyncio.iscoroutine(out):
                    await asyncio.wait_for(out, HOOK_TIMEOUT)
                ok += 1
            except Exception as e:      # noqa: BLE001 - a hook never stops us
                reason = ("timed out" if isinstance(e, asyncio.TimeoutError)
                          else f"{type(e).__name__}: {str(e)[:120]}")
                self.hook_failures.append((name, point, reason))
                self._say("plugin_hook_failed", plugin=name, point=point,
                          reason=reason)
        return ok

    def report(self) -> dict:
        return {"loaded": list(self.loaded),
                "broken": [{"name": n, "reason": r} for n, r in self.broken],
                "hook_failures": [{"name": n, "point": p, "reason": r}
                                  for n, p, r in self.hook_failures]}


def load_plugins(data_dir: str, names, trace=None) -> PluginHost:
    """Load exactly the named plugins from <data_dir>/plugins."""
    return PluginHost(trace).load(data_dir, names)


def register(app):
    """One-line hook for agent.py, the same shape as dream.register: builds
    the host on the app, or None when the config names no plugin."""
    names = list(getattr(app.cfg, "plugins_enabled", None) or [])
    if not names:
        app.plugins = None
        return None
    app.plugins = load_plugins(app.cfg.data_dir, names,
                               trace=getattr(app, "trace", None))
    return app.plugins
