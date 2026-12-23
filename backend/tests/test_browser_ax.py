"""browser_ax: the accessibility-tree layer lifted from browser-use.

The live half drives a real headless Chrome over pages served from this test,
so it needs no network and no account: navigation, a click that changes state,
a screenshot handed back to the caller, and a page that wedges so the step
fails cleanly instead of hanging.
"""

import asyncio
import http.server
import os
import re
import shutil
import threading

import pytest

from stick import browser as B
from stick import browser_ax as AX
import cdp_port  # noqa: E402

CHROME = (os.environ.get("STICK_CHROME") or shutil.which("google-chrome")
          or shutil.which("chromium") or shutil.which("chromium-browser"))

PAGE = b"""<!doctype html><html><head><title>Lift</title></head><body>
<h1>Lift</h1>
<label for="q">Search</label><input id="q" name="q">
<button id="go" onclick="document.getElementById('out').textContent='clicked'">Go</button>
<p id="out">before</p>
<a id="next" href="/two">Page two</a>
<input id="pw" type="password" name="pw">
</body></html>"""

TWO = (b"<!doctype html><html><head><title>Two</title></head><body>"
       b"<h1>Second page</h1><a id='back' href='/'>Back</a></body></html>")

COVERED = (b"<!doctype html><html><head><title>Covered</title></head><body>"
           b"<h1>Covered</h1>"
           b"<button id='under' onclick=\"document.title='clicked-the-"
           b"covered-one'\">Under</button>"
           b"<div id='consent' class='banner' style='position:absolute;left:0;"
           b"top:0;width:100%;height:100%;background:rgba(0,0,0,0.2)'></div>"
           b"</body></html>")

BLOCKED = (b"<!doctype html><html><head><title>Blocked</title></head><body>"
           b"<h1>Blocked</h1>"
           b"<button id='under2'>Under two</button>"
           b"<button id='cover' style='position:absolute;left:0;top:0;"
           b"width:100%;height:100%'>Cover</button></body></html>")

INNER = (b"<!doctype html><html><head><title>Inner</title></head><body>"
         b"<button id='in' onclick=\"document.getElementById('said').textContent="
         b"'frame clicked'\">Frame button</button>"
         b"<p id='said'>frame before</p></body></html>")

FRAMED = (b"<!doctype html><html><head><title>Framed</title></head><body>"
          b"<h1>Framed</h1><iframe src='/inner' width='400' height='200'></iframe>"
          b"</body></html>")

WEDGED = (b"<!doctype html><html><head><title>Wedged</title></head><body>"
          b"<h1>Wedged</h1><script>while(true){}</script></body></html>")


class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/two"):
            body = TWO
        elif self.path.startswith("/wedged"):
            body = WEDGED
        elif self.path.startswith("/covered"):
            body = COVERED
        elif self.path.startswith("/framed"):
            body = FRAMED
        elif self.path.startswith("/inner"):
            body = INNER
        elif self.path.startswith("/blocked"):
            body = BLOCKED
        else:
            body = PAGE
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def run(c):
    return asyncio.run(c)


def run_site(tmp_path, fn, chrome=CHROME):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    orig = B.check_url
    B.check_url = lambda u: u
    b = B.Browser(endpoint=cdp_port.endpoint(), chromium=chrome,
                  profile_dir=str(tmp_path / "prof"))

    async def go():
        try:
            await fn(b, base)
        finally:
            await b.close()
    try:
        run(go())
    finally:
        B.check_url = orig
        srv.shutdown()


pytestmark = pytest.mark.skipif(not CHROME, reason="no Chrome on this box")


def test_state_prints_controls_with_ids(tmp_path):
    async def go(b, base):
        out = await B.run("browser_open", {"url": base + "/"}, b, str(tmp_path))
        assert "Lift" in out
        state = await B.run("browser_state", {}, b, str(tmp_path))
        assert re.search(r'\[\d+\] textbox "Search"', state), state
        assert re.search(r'\[\d+\] button "Go"', state), state
        assert re.search(r'\[\d+\] link "Page two"', state), state
        # the password field prints as a control with no value, never its text
        assert re.search(r"^\[\d+\] textbox$", state, re.M), state
    run_site(tmp_path, go)


def test_click_by_id_changes_state(tmp_path):
    async def go(b, base):
        await B.run("browser_open", {"url": base + "/"}, b, str(tmp_path))
        state = await B.run("browser_state", {}, b, str(tmp_path))
        go_id = int(re.search(r"\[(\d+)\] button \"Go\"", state).group(1))
        out = await B.run("browser_click", {"id": go_id}, b, str(tmp_path))
        assert "[ok] click" in out and "page changed" in out, out
        assert "clicked" in out and "before" not in out, out
        # the id space survives the re-render: the next look still numbers it
        state = await B.run("browser_state", {}, b, str(tmp_path))
        assert re.search(r'\[\d+\] button "Go"', state)
    run_site(tmp_path, go)


def test_navigation_and_links(tmp_path):
    async def go(b, base):
        await B.run("browser_open", {"url": base + "/two"}, b, str(tmp_path))
        out = await B.run("browser_state", {}, b, str(tmp_path))
        assert "Second page" in out and "/two" in out
        await B.run("browser_open", {"url": base + "/"}, b, str(tmp_path))
        state = await B.run("browser_state", {}, b, str(tmp_path))
        nid = int(re.search(r"\[(\d+)\] link \"Page two\"", state).group(1))
        out = await B.run("browser_click", {"id": nid}, b, str(tmp_path))
        assert "navigated to" in out and "/two" in out, out
        assert "Second page" in out
    run_site(tmp_path, go)


def test_screenshot_is_handed_back(tmp_path):
    async def go(b, base):
        await B.run("browser_open", {"url": base + "/"}, b, str(tmp_path))
        name = await B.run("browser_screenshot", {}, b, str(tmp_path))
        assert name.endswith(".png") and "/" not in name, name
        path = tmp_path / name
        assert path.read_bytes().startswith(b"\x89PNG")
        assert path.stat().st_size > 1000
    run_site(tmp_path, go)


def test_wedged_page_fails_cleanly_and_recovers(tmp_path):
    async def go(b, base):
        await B.run("browser_open", {"url": base + "/"}, b, str(tmp_path))
        # the page's own script then blocks the renderer: every CDP call on it
        # would wait forever, which is exactly what a step must not do
        await b._eval(f"location.href='{base}/wedged'")
        out = await B.run("browser_state", {}, b, str(tmp_path), deadline=2.0)
        assert out.startswith("error:") and "stopped responding" in out, out
        # the browser was reset, so the next call works instead of queueing
        # behind a call that never returned
        out = await B.run("browser_open", {"url": base + "/"}, b, str(tmp_path),
                          deadline=30)
        assert "Lift" in out, out
        state = await B.run("browser_state", {}, b, str(tmp_path))
        assert re.search(r'\[\d+\] button "Go"', state), state
    run_site(tmp_path, go)


# ---------- the layer itself, without a browser ----------

class StubAx(AX.AxPage):
    """AxPage with the CDP calls replaced by answers a test controls."""

    def __init__(self, probes=None, kind=None, value="", point=None):
        super().__init__(object())
        self.probes = list(probes or [])
        self.kind = kind or {"tag": "INPUT", "type": "text"}
        self.value = value
        self.point = point or {"x": 10.0, "y": 20.0, "covered": False}
        self.calls = []

    async def _probe(self):
        if self.probes:
            return self.probes.pop(0)
        return {"ready": "complete", "idle": 999, "url": "https://a/", "doc": 1, "n": 0}

    async def _on_node(self, nid, fn, arg=None):
        if fn is AX.KIND_JS:
            return self.kind
        if fn is AX.VALUE_JS:
            return self.value
        if fn is AX.MOVED_JS:
            return False
        if fn is AX.SELECT_JS:
            return "Large size"
        if fn is AX.POINT_JS:
            return self.point
        return None

    async def _point(self, nid, editable_cover=False):
        return self.point

    async def _click_at(self, x, y):
        self.calls.append(("click", x, y))

    async def _key(self, key, key_code, text=None):
        self.calls.append(("key", key))

    async def _call(self, method, params=None, timeout=15):
        self.calls.append((method, params or {}))
        return {}

    async def _eval(self, fn):
        return ""

    async def settle(self, cap_ms=800, quiet_ms=80, since=0.0):
        return {"why": "quiet", "pending": 0, "ms": 1, "probe": None}


def test_change_line_says_what_happened():
    ax = StubAx()
    a = {"doc": 1, "url": "https://a/", "n": 4}
    assert run(ax._change(a, dict(a))) == "no change"
    assert run(ax._change(a, {**a, "n": 5})) == "page changed"
    assert run(ax._change(a, {**a, "url": "https://b/"})) == "navigated to https://b/"


def test_a_password_never_reaches_the_action_line():
    ax = StubAx(kind={"tag": "INPUT", "type": "password"}, value="hunter2")
    line = run(ax.type(4, "hunter2"))
    assert "characters, hidden" in line and "hunter2" not in line, line
    assert line.startswith("[ok] type") and "page changed" in line or "no change" in line


def test_a_select_is_set_not_clicked():
    ax = StubAx(kind={"tag": "SELECT", "type": "select-one"})
    line = run(ax.type(5, "Large size"))
    assert "Large size" in line, line
    assert not [c for c in ax.calls if c[0] == "click"]


def test_type_types_the_last_character_as_a_key():
    ax = StubAx()
    run(ax.type(4, "Zurich", enter=True))
    keys = [c for c in ax.calls if c[0] == "key"]
    assert ("key", "Enter") in keys
    sent = [c for c in ax.calls if c[0] == "Input.insertText"]
    assert sent and sent[0][1]["text"] == "Zuric"


def test_press_rejects_a_key_it_does_not_know():
    ax = StubAx()
    with pytest.raises(AX.AxError):
        run(ax.press("F13"))


class RealKeys(StubAx):
    _key = AX.AxPage._key          # the real key events, recorded by _call


def test_press_sends_a_real_key_event():
    ax = RealKeys()
    run(ax.press("Escape"))
    types = [c[1].get("type") for c in ax.calls if c[0] == "Input.dispatchKeyEvent"]
    assert types == ["rawKeyDown", "keyUp"], ax.calls


def test_selector_for_names_the_element():
    class ById(StubAx):
        async def _call(self, method, params=None, timeout=15):
            if method == "DOM.describeNode":
                return {"node": {"localName": "input",
                                 "attributes": ["id", "q", "name", "q"]}}
            return {}

    class ByName(StubAx):
        async def _call(self, method, params=None, timeout=15):
            if method == "DOM.describeNode":
                return {"node": {"localName": "input",
                                 "attributes": ["name", "q"]}}
            return {}

    assert run(ById().selector_for(4)) == "#q"
    assert run(ByName().selector_for(4)) == 'input[name="q"]'


class StubSettle(AX.AxPage):
    """Only the probe and the transport are replaced, so settle's own loop runs."""

    def __init__(self, probe=None):
        super().__init__(object())
        self.probe = probe or {"ready": "complete", "idle": 999,
                               "url": "https://a/", "doc": 1, "n": 0}

    async def _probe(self):
        return dict(self.probe)

    async def _call(self, method, params=None, timeout=15):
        return {}


def test_settle_does_not_return_while_a_request_is_in_flight():
    ax = StubSettle()
    ax.inflight["r1"] = AX.now()
    out = run(ax.settle(cap_ms=150, quiet_ms=20))
    assert out["why"] == "cap" and out["pending"] == 1, out


def test_settle_returns_when_the_page_is_quiet():
    ax = StubSettle()
    out = run(ax.settle(cap_ms=500, quiet_ms=20))
    assert out["why"] == "quiet", out


# ---------- the deadline is a clean failure, not a hang ----------

class _Hanging:
    broken = False
    last = {}

    async def state(self):
        await asyncio.sleep(60)


class _HangingBrowser:
    def __init__(self):
        self.resets = 0

    async def ax_page(self):
        return _Hanging()

    async def reset(self):
        self.resets += 1


def test_a_wedged_step_fails_cleanly_and_resets():
    b = _HangingBrowser()
    out = run(B.run("browser_state", {}, b, deadline=0.2))
    assert out.startswith("error:") and "stopped responding" in out, out
    assert b.resets == 1


class _BrokenAx:
    broken = True
    last = {}


class _FallbackBrowser:
    def __init__(self):
        self.state_calls = 0

    async def ax_page(self):
        return _BrokenAx()

    async def info(self):
        return {"url": "https://a/", "title": "t"}

    async def state(self, limit=60):
        self.state_calls += 1
        return ['[1] button "Go"']

    async def text(self, limit=8000):
        return "page text"


def test_a_browser_without_an_ax_tree_keeps_the_older_state_path():
    b = _FallbackBrowser()
    out = run(B.run("browser_state", {}, b))
    assert b.state_calls == 1
    assert '[1] button "Go"' in out


def test_a_covered_control_is_not_clicked(tmp_path):
    """The row's second claim: an occluded control is not clicked.

    A control under a full-page overlay is still in the accessibility tree, so
    a click by id reaches the hit test with something else at the point. The
    wrong behaviour here is the quiet one: the click lands on the overlay, the
    page does not change, and the answer says the click worked.
    """
    async def go(b, base):
        await B.run("browser_open", {"url": base + "/covered"}, b, str(tmp_path))
        state = await B.run("browser_state", {}, b, str(tmp_path))
        m = re.search(r'\[(\d+)\] button "Under"', state)
        assert m, state
        out = await B.run("browser_click", {"id": int(m.group(1))}, b,
                          str(tmp_path))
        assert "clicked-the-covered-one" not in out, out
        assert "[ok] click" not in out, out
        # and the sentence names what is in the way. A consent banner is a div
        # with no role and no text, so the tree gives it nothing to read out:
        # `covered by [9] generic ""` tells him nothing, and its id is the one
        # thing the page already says about it.
        assert "covered by" in out, out
        assert "id=consent" in out, out
        assert 'generic ""' not in out, out
        # and no number he cannot find: the consent div is not a control, so
        # the state never listed it and a [9] here would match nothing on the
        # page he just read
        covered = out.split("covered by", 1)[1].split(";", 1)[0]
        assert "[" not in covered, covered
    run_site(tmp_path, go)


def test_a_control_inside_a_same_origin_frame_is_addressable(tmp_path):
    """The row's third claim: a control in a same-origin frame is addressable.

    The frame walk and the offset arithmetic are what make a button inside an
    iframe clickable; without them the state shows the frame's text and no
    control, and the click has nothing to hit.
    """
    async def go(b, base):
        await B.run("browser_open", {"url": base + "/framed"}, b, str(tmp_path))
        state = await B.run("browser_state", {}, b, str(tmp_path))
        m = re.search(r'\[(\d+)\] button "Frame button"', state)
        assert m, state
        out = await B.run("browser_click", {"id": int(m.group(1))}, b,
                          str(tmp_path))
        # the click landed on the frame's control: the answer names it and
        # says the page changed, which the top-level text alone cannot show
        assert "[ok] click" in out, out
        assert 'button "Frame button"' in out, out
    run_site(tmp_path, go)


def test_a_control_in_the_way_keeps_the_number_the_state_gave_it(tmp_path):
    """The other half of the number rule: when the blocker IS a control, the
    state listed it, so the failure line must carry that same number - the one
    thing that lets him find it in the state he was looking at."""
    async def go(b, base):
        await B.run("browser_open", {"url": base + "/blocked"}, b, str(tmp_path))
        state = await B.run("browser_state", {}, b, str(tmp_path))
        m = re.search(r'\[(\d+)\] button "Under two"', state)
        cover = re.search(r'\[(\d+)\] button "Cover"', state)
        assert m and cover, state
        out = await B.run("browser_click", {"id": int(m.group(1))}, b,
                          str(tmp_path))
        assert "covered by" in out, out
        assert f"[{cover.group(1)}]" in out, (out, state)
        assert "button" in out and "Cover" in out, out
    run_site(tmp_path, go)
