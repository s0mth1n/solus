"""B06: every door into the shared browser takes the lease.

The owner's turn, a delegated worker and the app all drive ONE browser (on the
phone, one WebView). agent._browser_call holds `_browser_lease` around each
call so two of them never act on the page at once. But three doors in tools.py
called `app.browser_run` straight: open_url (the front's "open <url>" prefetch,
a bare-URL web_search, a weak-match read) and the named-engine web_search. Any
of them could navigate the page out from under a worker mid-call, which is the
shape of B06 on the phone: a worker's fills came back "not found" while the
front turn opened another page.

These tests hold the lease with a slow call and then knock on each of those
doors: the second call must start only after the first has ended. The last
test reads the source so a new direct call cannot slip back in.
"""
import ast
import asyncio
import pathlib
import warnings

from stick import tools
from test_core import make_app, run

STICK = pathlib.Path(__file__).resolve().parents[1] / "stick"


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    order = []

    async def slow(name, args, out_dir="."):
        order.append(("start", name))
        await asyncio.sleep(0.15)
        order.append(("end", name))
        return "T\nhttps://example.com/\n\nbody"
    app.browser_run = slow
    return app, srv, order


def _never_overlapped(order):
    depth = 0
    for kind, _name in order:
        depth += 1 if kind == "start" else -1
        assert depth <= 1, order
    assert depth == 0, order


def test_the_open_url_prefetch_waits_for_a_worker_holding_the_page(tmp_path):
    app, srv, order = _app(tmp_path)

    async def go():
        worker = asyncio.create_task(
            app._browser_call("browser_click", {"id": 3}))
        await asyncio.sleep(0.02)                 # the worker is mid-call
        out = await tools.open_url("https://example.com/", None, app)
        await worker
        return out
    out = run(go())
    srv.stop()
    assert "body" in out
    assert len(order) == 4, order
    _never_overlapped(order)
    assert not app._browser_lease.locked()


def test_a_named_engine_search_waits_for_the_lease(tmp_path):
    app, srv, order = _app(tmp_path)

    async def go():
        worker = asyncio.create_task(
            app._browser_call("browser_fill", {"fields": []}))
        await asyncio.sleep(0.02)
        out = await tools._web_search_inner(
            {"query": "solus agent", "engine": "bing"}, None, app)
        await worker
        return out
    out = run(go())
    srv.stop()
    assert out.startswith("Results from Bing in the browser")
    assert len(order) == 4, order
    _never_overlapped(order)


def test_without_an_agent_the_tools_still_run_the_browser(tmp_path):
    """A bare app object (the tool layer's own tests, a script) has no lease
    to take: the door falls back to browser_run rather than losing the page."""
    got = []

    class App:
        class cfg:
            data_dir = str(tmp_path)

        async def browser_run(self, name, args, out_dir="."):
            got.append(name)
            return "T\nhttps://example.com/\n\nbody"
    out = run(tools.open_url("https://example.com/", None, App()))
    assert "body" in out and got == ["browser_open"]


def test_nothing_outside_the_lease_calls_browser_run():
    """Read the source: browser_run is fetched in two places only, inside
    _browser_call (under the lease) and in tools._browser_runner, whose
    fallback is for an app with no lease. A new direct use is a new B06."""
    uses = set()
    for path in STICK.glob("*.py"):
        with warnings.catch_warnings():    # an escape in a docstring
            warnings.simplefilter("ignore", SyntaxWarning)
            tree = ast.parse(path.read_text())
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(fn):
                attr = (isinstance(node, ast.Attribute)
                        and node.attr == "browser_run"
                        and isinstance(node.ctx, ast.Load))
                fetched = (isinstance(node, ast.Call)
                           and isinstance(node.func, ast.Name)
                           and node.func.id == "getattr"
                           and len(node.args) >= 2
                           and isinstance(node.args[1], ast.Constant)
                           and node.args[1].value == "browser_run")
                if attr or fetched:
                    uses.add((path.name, fn.name))
    assert uses == {("agent.py", "_browser_call"),
                    ("tools.py", "_browser_runner")}, sorted(uses)
