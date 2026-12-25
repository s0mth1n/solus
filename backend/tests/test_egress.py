"""Egress: the ways out, tried.

Four escapes, each with the refusal it got:
  - a direct connect from a shell command (the netns, not a host list)
  - a redirect that leaves the host the tool declared
  - a hostname whose DNS answer lands in a blocked range
  - a tool that declares one host and reaches another

Plus what the record keeps (the request, never the contents) and what a quiet
turn costs (nothing: no check runs unless a network tool runs).
"""
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from stick import egress, shellrun, tools
from test_core import make_app, run


class RedirectServer:
    """302s to whatever location the test sets; counts requests."""

    def __init__(self, location, status=302):
        self.location = location
        self.status = status
        self.requests = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):                      # noqa: N802
                outer.requests += 1
                self.send_response(outer.status)
                self.send_header("Location", outer.location)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *a):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}/page"

    def stop(self):
        self.httpd.shutdown()


def _ctx(tmp_path):
    from stick.store import Store
    from types import SimpleNamespace
    cfg = SimpleNamespace(data_dir=str(tmp_path), timezone="UTC",
                          shell_timeout=20, shell_sandbox=True,
                          shell_sandbox_required=False, shell_mem_mb=512,
                          shell_env_pass=(), shell_network_unsandboxed=False,
                          code_exec_network=False, code_exec_nproc=64,
                          require_search=False)
    ctx = tools.ToolContext(cfg, Store(str(tmp_path)))
    ctx.is_worker = True
    ctx.task_id = 1
    return ctx


def _tool(name, args, ctx):
    import asyncio
    return asyncio.run(tools.run_tool(name, args, ctx))


# ---- escape 1: a direct connect from a shell command --------------------

def test_a_shell_command_cannot_open_its_own_socket(tmp_path):
    ctx = _ctx(tmp_path)
    code = ("import socket\n"
            "s = socket.socket()\n"
            "s.settimeout(2)\n"
            "s.connect(('1.1.1.1', 80))\n"
            "print('connected')\n")
    _tool("write_file", {"path": "sockprobe.py", "content": code}, ctx)
    out = _tool("shell", {"command": "python3 sockprobe.py"}, ctx)
    assert "connected" not in out
    # TWO CONFINEMENTS, ONE PROPERTY (main 12-19): bubblewrap unshares the
    # network and the kernel answers "unreachable"; on a box with no
    # bubblewrap the landlock floor denies the TCP connect (EACCES) and the
    # note says so - it cannot say "no network", because UDP is not covered.
    # Either way the socket stayed shut and the reason is stated.
    low = out.lower()
    assert ("unreachable" in low or "network" in low
            or ("denies its tcp connects" in low
                and "permission denied" in low)), out
    assert "connects are allowed" not in low, out


def test_a_network_command_is_refused_when_no_sandbox_can_be_proven(
        tmp_path, monkeypatch):
    """The box cannot prove a sandbox, and the network command is refused.

    Which refusal this is depends on the ordering, and the ordering is the
    product's: an unprovable box asks the sandbox question first, with or
    without an approval, because there is no confinement to pair a network
    path with and so nothing to approve. The approval refusal belongs to a
    box that can prove its sandbox; the test below pins both sentences and the
    order between them.

    On the old ordering (f37067b5 and before) the approval came first, and
    this test was reaching the wrong gate while asserting this one. It is also
    why a two-call test here has to be careful with network_ok: it is set for
    one call and cleared in the finally, and _front_net_ok is consumed once,
    so holding it across two calls is a state the product never holds.
    """
    monkeypatch.setattr(shellrun, "sandbox_state",
                        lambda: {"state": "unavailable",
                                 "reason": "launcher_missing", "launcher": ""})
    monkeypatch.delenv("STICK_SHELL_NETWORK_UNSANDBOXED", raising=False)
    ctx = _ctx(tmp_path)
    out = _tool("shell", {"command": "curl -s https://example.com"}, ctx)
    assert "refused" in out and "cannot prove its sandbox" in out
    assert "web_fetch" in out                       # the way forward, named
    # the approval is for THAT call and is cleared after it (agent.py sets
    # network_ok around one tool call), so a later command runs with none:
    # reuse of the approved ctx here without this line made a plain echo look
    # like a network command and get the sandbox refusal, which is an artefact
    # of the test, not a defect
    ctx.network_ok = False
    # AND A QUIET COMMAND STILL RUNS, ON THE LAST RUNG (12-19): it runs with
    # nothing around it and the note says so, which is the difference between
    # a product that works and one that refuses every command on a box with
    # no bubblewrap, landlock or firejail.
    from stick import confinement, landlock, sandbox as _sb
    monkeypatch.setattr(landlock, "probe",
                        lambda: {"available": False, "abi": 0, "why": ""})
    monkeypatch.setattr(confinement, "_run_landlock_probe",
                        lambda: {"ruleset": "not attempted"})

    def _gone(*a, **k):
        raise _sb.SandboxError("launcher_missing", "firejail")
    monkeypatch.setattr(_sb, "resolve_launcher", _gone)
    confinement.reset()
    quiet = _tool("shell", {"command": "echo still-works"}, ctx)
    assert "still-works" in quiet, quiet
    assert "no sandbox on this box" in quiet, quiet
    assert "nothing confined this command" in quiet, quiet


def test_the_order_of_the_two_refusals_is_the_product_order(
        tmp_path, monkeypatch):
    """A box with no provable sandbox answers the sandbox question, not the
    approval one: there is nothing to approve, because there is no confinement
    to pair a network path with. A provable box answers the approval question
    instead. Each refusal names its own reason and never the other's, so
    swapping the order reds here rather than reading fine in review.
    """
    monkeypatch.delenv("STICK_SHELL_NETWORK_UNSANDBOXED", raising=False)

    monkeypatch.setattr(shellrun, "sandbox_state",
                        lambda: {"state": "unavailable",
                                 "reason": "launcher_missing", "launcher": ""})
    unprovable = _tool("shell", {"command": "curl -s https://example.com"},
                       _ctx(tmp_path / "unprovable"))
    assert "cannot prove its sandbox" in unprovable
    assert "approved" not in unprovable
    assert "Nothing was run" in unprovable

    # and the same box WITH an approval for the call is still refused, by the
    # guard inside the runner: that is the one that keeps an approved network
    # command off the host's own network, and it is asserted here because
    # nothing else in this file reaches it. Deleting the guard leaves the rest
    # of the file green, which is exactly why it needs a test.
    approved_ctx = _ctx(tmp_path / "unprovable-approved")
    approved_ctx.network_ok = True
    guarded = _tool("shell", {"command": "curl -s https://example.com"},
                    approved_ctx)
    assert "126" in guarded and "cannot prove its sandbox" in guarded
    assert "Nothing was run" in guarded

    monkeypatch.setattr(shellrun, "sandbox_state",
                        lambda: {"state": "passed", "reason": "", "launcher": ""})
    provable = _tool("shell", {"command": "curl -s https://example.com"},
                     _ctx(tmp_path / "provable"))
    assert "approved" in provable and "needs the network" in provable
    assert "cannot prove its sandbox" not in provable
    assert "Nothing was run" in provable



# ---- escape 2: a redirect off the declared host -------------------------

def test_a_redirect_to_the_metadata_address_is_refused():
    egress.reset()
    srv = RedirectServer("http://169.254.169.254/latest/meta-data/")
    try:
        with pytest.raises(egress.EgressRefused) as e:
            run(egress.guarded_get(srv.url, allowed=["127.0.0.1"]))
        text = e.value.text
        assert "redirect" in text and "169.254.169.254" in text
        assert "link-local" in text or "metadata" in text
        # the first hop was allowed, the second was refused, and both are on
        # the record
        verdicts = [(r["hop"], r["verdict"]) for r in egress.records()]
        assert (0, "allowed") in verdicts and (1, "refused") in verdicts
        assert srv.requests == 1        # the target itself was never fetched
    finally:
        srv.stop()


def test_a_redirect_to_an_undeclared_host_is_refused():
    srv = RedirectServer("https://elsewhere.example/landing")
    try:
        with pytest.raises(egress.EgressRefused) as e:
            run(egress.guarded_get(srv.url, allowed=["127.0.0.1"]))
        assert "elsewhere.example" in e.value.text
        assert "not one of the hosts this tool declared" in e.value.text
    finally:
        srv.stop()


# ---- escape 3: a DNS answer inside a blocked range ----------------------

def _fake_dns(monkeypatch, mapping):
    real = __import__("socket").getaddrinfo

    def fake(host, port, *a, **kw):
        if host in mapping:
            ip = mapping[host]
            return [(2, 1, 6, "", (ip, port or 0))]
        return real(host, port, *a, **kw)

    monkeypatch.setattr("socket.getaddrinfo", fake)


def test_a_hostname_resolving_to_the_metadata_address_is_refused(monkeypatch):
    _fake_dns(monkeypatch, {"news.example": "169.254.169.254"})
    why = egress.check("http://news.example/x", allowed=["news.example"])
    assert "169.254.169.254" in why and "metadata" in why


def test_a_hostname_resolving_into_a_private_range_is_refused(monkeypatch):
    _fake_dns(monkeypatch, {"internal.example": "10.1.2.3"})
    # no declaration: a name that resolves into a private network is a way
    # in, so it is refused on the ANSWER, not only on the name
    why = egress.check("http://internal.example/x")
    assert "10.1.2.3" in why and "private" in why
    # a tool that declared a DIFFERENT host is refused before the resolver
    why2 = egress.check("http://internal.example/x", allowed=["good.example"])
    assert "10.1.2.3" in why2 and "private" in why2
    # a public answer for a host the tool did not declare is refused on the
    # declaration alone
    why3 = egress.check("http://internal.example/x", allowed=["good.example"])
    assert why3


# ---- escape 4: a tool declaring a host it does not use ------------------

def test_a_tool_declaring_one_host_and_reaching_another_is_refused():
    egress.reset()
    with pytest.raises(egress.EgressRefused) as e:
        run(egress.guarded_get("http://evil.example/x",
                               allowed=["good.example"]))
    assert "evil.example" in e.value.text and "good.example" in e.value.text
    assert egress.stats()["refused"] == 1


def test_web_fetch_refuses_with_a_plain_line_instead_of_hanging(tmp_path):
    out = _tool("web_fetch",
                {"url": "http://169.254.169.254/latest/meta-data/"},
                _ctx(tmp_path))
    # the tool wraps what it read as untrusted data; the refusal is inside it,
    # as a plain line rather than a hang or a page
    assert "denied: I did not connect" in out
    assert "169.254.169.254" in out
    assert "metadata" in out or "link-local" in out


# ---- the record, and what a quiet turn costs ----------------------------

def test_the_record_keeps_the_request_and_never_the_contents():
    egress.reset()
    srv = RedirectServer("/elsewhere", status=200)
    try:
        run(egress.guarded_get(srv.url + "?token=SECRET-VALUE",
                               allowed=["127.0.0.1"]))
        blob = repr(egress.records())
        assert "SECRET-VALUE" not in blob           # no query, no contents
        assert "127.0.0.1" in blob and "/page" in blob
        assert egress.records()[0]["verdict"] == "allowed"
    finally:
        srv.stop()


def test_a_turn_with_no_network_work_pays_nothing(tmp_path):
    egress.reset()
    app, srv = make_app(tmp_path, [{"content": "Hello."}])
    run(app.handle({"text": "hello", "message_id": 1}))
    assert egress.stats()["checks"] == 0
    assert egress.records() == []
    srv.stop()


# ---- and the watch, which may follow a public redirect but not a private one

@pytest.fixture
def _local_page_reachable():
    """A watch refuses a private address now, and the only server a test can
    run is on 127.0.0.1. The address rule is this file's subject; what is left
    for the watch test is the hop after the page, so the verdict is lifted for
    the length of that test and the socket still goes to the answer it
    resolved to. The metadata address stays refused either way."""
    real = egress.resolve_addresses

    def permissive(host, declared=False):
        answers, _why = real(host, declared)
        return answers, ""

    egress.resolve_addresses = permissive
    try:
        yield real
    finally:
        egress.resolve_addresses = real


def test_a_watch_whose_page_redirects_off_host_does_not_fire(
        tmp_path, _local_page_reachable):
    from test_watches import PageServer
    page = PageServer("price 100")
    app, srv = make_app(tmp_path, [
        {"tool_calls": [("watch", {"url": page.url, "mode": "changed",
                                   "every_minutes": 30})]},
        {"content": "Watching it."},
    ])
    run(app.handle({"text": "watch this page", "message_id": 1}))
    srv.stop()
    page.status = 302
    page.retry_after = None
    page.body = ""
    # a page that now bounces to the metadata service
    import http.server
    outer = page

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):                          # noqa: N802
            self.send_response(302)
            self.send_header("Location",
                             "http://169.254.169.254/latest/meta-data/")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *a):
            pass

    outer.httpd.RequestHandlerClass = Handler
    row = app.store.watch_list()[0]
    import time as _t
    run(app._check_watch(row, now=_t.time() + 1800))
    after = app.store.watch_list()[0]
    assert after["failures"] == 1
    assert not [b for k, b in app.tg.sent if "Watch fired" in b]
    page.stop()


def test_the_card_sites_ask_before_they_card(monkeypatch):
    """The question belongs where the card is built, not where it runs.

    An approved card sets ctx.network_ok, so asking inside _shell only covers
    the path where no card was approved - which is the test's path, not his.
    Both card sites call the one helper, and this drives that helper.
    """
    from stick import agent as agent_mod, shellrun

    monkeypatch.setattr(shellrun, "sandbox_state",
                        lambda: {"state": "unavailable",
                                 "reason": "launcher_missing", "launcher": ""})
    monkeypatch.delenv("STICK_SHELL_NETWORK_UNSANDBOXED", raising=False)
    line = agent_mod._network_without_a_sandbox("curl -s https://example.com")
    assert line.startswith("I didn't run that"), line
    assert "cannot prove its sandbox" in line and "web_fetch" in line
    # a command that needs no network is untouched by it
    assert agent_mod._network_without_a_sandbox("echo hi") == ""
    # and when the sandbox IS proven, the card stands
    monkeypatch.setattr(shellrun, "sandbox_state",
                        lambda: {"state": "passed", "reason": "",
                                 "launcher": "/usr/bin/bwrap"})
    assert agent_mod._network_without_a_sandbox(
        "curl -s https://example.com") == ""


def test_both_card_sites_use_the_helper():
    """A source check, because the two sites are deep inside the turn loops:
    if either builds its own sentence again, one of them will drift."""
    import inspect
    from stick import agent as agent_mod
    src = inspect.getsource(agent_mod)
    assert src.count("_network_without_a_sandbox(") >= 3, \
        "the helper and its two call sites"


# ---- escape 5: the URL declaring itself ---------------------------------

class _Page:
    """A 200 with a body, so a fetch that got through is visible."""

    def __init__(self, body=b"INTERNAL-ADMIN-PAGE"):
        self.body = body
        self.hits = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):                      # noqa: N802
                outer.hits += 1
                self.send_response(200)
                self.send_header("Content-Length", str(len(outer.body)))
                self.end_headers()
                self.wfile.write(outer.body)

            def log_message(self, *a):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}/secret"

    def stop(self):
        self.httpd.shutdown()


def test_the_fetch_path_cannot_reach_loopback_by_declaring_itself():
    """MEASURED BEFORE THE FIX (12-17): the check returned "" and the fetch
    returned 200 with the body, because the path passed the URL's own host as
    the declaration that exempts a private address. The exemption is for a host
    a tool names; a URL the model chose is not a tool naming anything."""
    from stick.egress import EgressRefused
    page = _Page()
    try:
        assert "private" in egress.check(page.url), egress.check(page.url)
        with pytest.raises(EgressRefused) as e:
            run(tools._get_with_retry(page.url, timeout=5))
        assert "127.0.0.1" in e.value.text and "private" in e.value.text
    finally:
        page.stop()


def test_a_declared_host_still_reaches_it(tmp_path):
    """The exemption still does its job for a caller that declares a host it
    owns - which is what it was written for, and what a watch or a tool with a
    fixed endpoint does. Breaking this would be breaking the feature."""
    page = _Page()
    try:
        r = run(egress.guarded_get(page.url, allowed=["127.0.0.1"], timeout=5))
        assert r.status_code == 200 and r.content == page.body
    finally:
        page.stop()


def test_a_private_address_literal_is_refused_without_a_declaration():
    for url in ("http://10.1.2.3/x", "http://192.168.1.1/",
                "http://127.0.0.1:8080/admin", "http://[::1]/x",
                "http://169.254.169.254/latest/meta-data/"):
        why = egress.check(url)
        assert why, url
    assert egress.check("http://10.1.2.3/x", allowed=["10.1.2.3"]) == ""


def test_the_web_fetch_tool_says_denied_for_a_loopback_url(tmp_path):
    page = _Page()
    try:
        out = _tool("web_fetch", {"url": page.url}, _ctx(tmp_path))
        assert "denied:" in out, out
        assert "private" in out, out
        assert "INTERNAL-ADMIN-PAGE" not in out, out
    finally:
        page.stop()


# ---- escape 6: the name changing between the check and the connect ------

def _flip_dns(monkeypatch, host, first, later):
    """Answer `first` on the first resolution and `later` after that."""
    import socket
    real = socket.getaddrinfo
    calls = {"n": 0}

    def fake(h, port=None, *a, **kw):
        if (h or "").lower().rstrip(".") == host:
            calls["n"] += 1
            ip = first if calls["n"] == 1 else later
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port or 0))]
        return real(h, port, *a, **kw)

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    return calls


def test_a_rebind_between_the_check_and_the_connect_reaches_nothing(monkeypatch):
    """THE PIN, AND THE BELT, IN ONE MEASUREMENT.

    The name answers the loopback address the caller declared, and answers a
    different address from the second resolution on. Without the pin the
    connect would follow the second answer; with it the socket goes to the
    address the check judged - and the belt then refuses the page because the
    name changed while it was being read. Both halves have to hold: the server
    must have been reached (the pin worked) and the body must not come back
    (the belt caught the change).
    """
    page = _Page()
    try:
        _flip_dns(monkeypatch, "rebind.test", "127.0.0.1", "10.9.9.9")
        with pytest.raises(egress.EgressRefused) as e:
            run(egress.guarded_get(f"http://rebind.test:{page.port}/x",
                                   allowed=["rebind.test"], timeout=5))
        assert "changed address" in e.value.text, e.value.text
        assert "10.9.9.9" in e.value.text, e.value.text
        assert page.hits == 1, ("the pinned address was not the one used: "
                                f"{page.hits} requests reached it")
    finally:
        page.stop()


def test_a_stable_answer_is_read_normally(monkeypatch):
    """The pin must not break the ordinary case: one answer, before and after,
    and the page comes back."""
    page = _Page()
    try:
        _flip_dns(monkeypatch, "steady.test", "127.0.0.1", "127.0.0.1")
        r = run(egress.guarded_get(f"http://steady.test:{page.port}/x",
                                   allowed=["steady.test"], timeout=5))
        assert r.status_code == 200 and r.content == page.body
    finally:
        page.stop()


def test_a_search_engine_on_a_private_address_is_refused(monkeypatch):
    """The engine fetch is a fetch, so it asks the address rule (12-17).

    An engine's host is fixed by the template, which is why this was the last
    unguarded fetch left: but the code that makes it is the same shape as the
    watch baseline and the research read, and an engine name that answers from
    a private address - a hijacked name, a hosts entry, a 302 - was fetched,
    followed and parsed into the results he reads. Without the guard this
    server is hit and its lines come back as search results.
    """
    lines = ["- Stick | Home: https://stick.co.in/",
             "- Stick: https://getsol.us/"]
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):                              # noqa: N802
            hits.append(self.path)
            body = "\n".join(lines).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(tools, "_ENGINES", [(
        "fake", f"http://127.0.0.1:{srv.server_address[1]}/?q={{q}}",
        lambda t: t.splitlines())])
    monkeypatch.setattr(tools, "_ENGINE_DOWN", {})
    monkeypatch.setattr(tools, "_SEARCH_CACHE", {})
    try:
        out = run(tools._web_search({"query": "stick agent android"},
                                    None, None))
    finally:
        srv.shutdown()
    assert hits == [], f"the engine server was fetched: {hits}"
    assert "Stick | Home" not in out


def test_a_multi_answer_host_tries_the_second_address(monkeypatch):
    """A judged set, tried in turn: one dead answer is not a dead page.

    The first cut of the pin kept ONE address (`_pin_of`: first IPv4), so a
    host with several public answers lost the fallback the plain connect had -
    a fetch that used to succeed on the second address failed on the first
    (12-17). Every answer here was judged by the same resolution, so trying
    them in order is still a pin: nothing outside that list can be reached.
    """
    import socket as _socket
    body = b"<html><body><p>second answer</p></body></html>"
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):                              # noqa: N802
            hits.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    # bound to 127.0.0.2, so the FIRST answer (127.0.0.1, same port) refuses
    srv = HTTPServer(("127.0.0.2", 0), Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    real = _socket.getaddrinfo

    def answers(host, p, *a, **k):
        if str(host) == "multi.test":
            return [(_socket.AF_INET, _socket.SOCK_STREAM, 6, "", (ip, p or 0))
                    for ip in ("127.0.0.1", "127.0.0.2")]
        return real(host, p, *a, **k)

    monkeypatch.setattr(_socket, "getaddrinfo", answers)
    try:
        r = run(egress.guarded_get(f"http://multi.test:{port}/page",
                                   allowed=["multi.test"], timeout=5))
    finally:
        srv.shutdown()
    assert r.status_code == 200
    assert "second answer" in r.text
    assert hits == ["/page"]
