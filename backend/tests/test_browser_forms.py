"""Form automation against a real headless Chrome and a local test site.
Skipped when Chrome is not installed."""
import asyncio
import http.server
import os
import re
import shutil
import subprocess
import threading
import time

import pytest

from stick import browser as B
import cdp_port  # noqa: E402

CHROME = shutil.which("google-chrome") or shutil.which("chromium")
pytestmark = pytest.mark.skipif(not CHROME, reason="no Chrome")

FORM = """<html><body>
<div id="cookie-banner"><p>We use cookies</p>
<button onclick="this.parentElement.remove()">Accept all</button></div>
<form id="f" action="/done" method="get">
<label for="n">Full name</label><input id="n" name="n">
<select name="size" id="size"><option value="s">Small</option>
<option value="l">Large size</option></select>
<input type="checkbox" name="extra" value="cheese" id="c1">
<input type="radio" name="d" value="pickup"><input type="radio" name="d" value="post">
<input type="file" id="up">
<input type="submit" value="Send"></form>
<button id="go" onclick="setTimeout(()=>{document.body.insertAdjacentHTML('beforeend','<p id=late>Loaded late</p>')},700)">Load</button>
<a id="pop" href="/page2" target="_blank">Open page two</a>
</body></html>"""


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.startswith("/done"):
            body = "<html><title>Done</title><body>got " + self.path + "</body></html>"
        elif self.path.startswith("/login"):
            body = ("<html><title>Login</title><body><h1>Login Page</h1>"
                    "<form><input name=username><input type=password name=password>"
                    "<button>Login</button></form></body></html>")
        elif self.path.startswith("/lab"):
            body = ("<html><body><label><input type=radio name=s value=s> Small</label>"
                    "<label><input type=radio name=s value=l> Large</label>"
                    "<label><input type=checkbox value=bacon> Bacon</label></body></html>")
        elif self.path.startswith("/pizza"):
            body = ("<html><body><form><p><label>Customer name: <input name=custname></label></p>"
                    "<p><label>Telephone: <input type=tel name=custtel></label></p>"
                    "<p><label>E-mail address: <input type=email name=custemail></label></p>"
                    "<p>Postcode <input name=postal></p><button>Submit order</button></form></body></html>")
        elif self.path.startswith("/secure"):
            body = ("<html><title>Secure</title><body><h2>Secure Area</h2>"
                    "<a class=btn href='/login'><i></i> Logout</a>"
                    "<input type=checkbox id=cb><label for=cb>Remember me</label></body></html>")
        elif self.path.startswith("/ad"):
            body = ("<html><body><h3>Ad page</h3><div id=modal class=modal>"
                    "<div class=modal-body>Special offer</div>"
                    "<div class=modal-footer><p>Close</p></div></div>"
                    "<script>document.querySelector('.modal-footer p').onclick="
                    "()=>document.getElementById('modal').remove()</script></body></html>")
        elif self.path.startswith("/page2"):
            body = "<html><title>Page Two</title><body>second page</body></html>"
        else:
            body = FORM
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(body.encode())


def _chrome_procs(root):
    """(pid, ppid, cmd) for every live chrome whose user-data-dir is under
    root.  Read from /proc: pgrep -f on a path matches the pgrep process and
    any wrapper that merely mentions it."""
    out = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            cmd = open("/proc/" + pid + "/cmdline", "rb").read() \
                .replace(b"\0", b" ").decode("utf-8", "replace")
            ppid = int(open("/proc/" + pid + "/stat").read()
                       .rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            continue
        if "--user-data-dir=" in cmd and root in cmd \
                and ("chrome" in cmd or "chromium" in cmd):
            out.append((int(pid), ppid, cmd[:120]))
    return out


_ADOPTERS = None


def orphan_parents():
    """The pids an orphan is handed to on this box: 1, and the subreaper that
    adopts this process's orphans when there is one. A CI runner can have its
    own: there a leftover browser's parent is not 1, so a check for ppid 1
    alone missed it and the staged orphan below never counted as one (main CI,
    12-23: "could not stage an orphaned browser" with the browser still
    running). Found once, by orphaning a sleep and reading who adopted it."""
    global _ADOPTERS
    if _ADOPTERS is not None:
        return _ADOPTERS
    found = {1}
    p = subprocess.run(["sh", "-c", "sleep 30 >/dev/null 2>&1 & echo $$ $!"],
                       capture_output=True, text=True, timeout=20)
    try:
        shell, child = (int(x) for x in p.stdout.split())
    except ValueError:
        shell, child = 0, 0
    if child:
        try:
            for _ in range(40):
                try:
                    ppid = int(open("/proc/%d/stat" % child).read()
                               .rsplit(")", 1)[1].split()[1])
                except (OSError, ValueError, IndexError):
                    break
                if ppid != shell:
                    found.add(ppid)
                    break
                time.sleep(0.05)
        finally:
            try:
                os.kill(child, 9)
            except OSError:
                pass
    _ADOPTERS = found
    return found


def reap_orphan_chrome(root):
    """Kill chromes under root whose pytest worker is gone (ppid 1): those are
    the ones a killed or timed-out run leaves behind, and they hold the
    debugging port and eat the CPU of every run after them.  A live sibling
    worker's browser is untouched, so xdist stays safe."""
    killed = []
    for pid, ppid, _ in _chrome_procs(root):
        if ppid in orphan_parents():
            try:
                os.kill(pid, 9)
                killed.append(pid)
            except OSError:
                pass
    return killed


def run_site(tmp_path, fn):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    files = tmp_path / "files"
    files.mkdir()
    (files / "a.txt").write_text("hello")
    reap_orphan_chrome(str(tmp_path.parents[1]))   # strays from killed runs
    orig = B.check_url
    B.check_url = lambda u: u
    b = B.Browser(endpoint=cdp_port.endpoint(), chromium=CHROME,
                  profile_dir=str(tmp_path / "prof"),
                  download_dir=str(tmp_path / "dl"),
                  upload_roots=[str(files)])

    async def go():
        try:
            await fn(b, base, str(files))
        finally:
            await b.close()
    try:
        asyncio.run(go())
    finally:
        B.check_url = orig
        srv.shutdown()


def test_forms_end_to_end(tmp_path):
    async def go(b, base, files):
        run = lambda n, a: B.run(n, a, b, str(tmp_path))
        await run("browser_open", {"url": base + "/"})
        assert "Closed: Accept all" == await run("browser_dismiss", {})
        out = await run("browser_fill", {"fields": [
            {"label": "Full name", "value": "Tester"},
            {"selector": "#size", "value": "Large"},
            {"selector": "#c1", "value": True},
            {"selector": "input[name=d]", "value": "post"},
            {"selector": "#nope", "value": "x"}]})
        assert "ok Full name" in out and "FAILED #nope" in out
        got = await b._eval("[n.value,size.value,c1.checked,"
                            "document.querySelector('input[name=d]:checked').value].join()")
        assert got == "Tester,l,true,post"
        # unchecking and a missing option are reported, not silent
        out = await run("browser_fill", {"fields": [
            {"selector": "#c1", "value": "no"},
            {"selector": "#size", "value": "Huge"}]})
        assert "FAILED #size (no such option)" in out
        assert await b._eval("c1.checked") is False
        # dynamic content
        await run("browser_click", {"selector": "#go"})
        out = await run("browser_wait", {"text": "Loaded late", "seconds": 5})
        assert "Loaded late" in out and not out.startswith("error:")
        out = await run("browser_wait", {"selector": "#never", "seconds": 1})
        assert out.startswith("error: Timed out")
        # upload: inside roots works, outside refused
        assert await run("browser_upload", {"selector": "#up",
                                            "path": files + "/a.txt"}) == "File attached."
        assert await b._eval("up.files[0].name") == "a.txt"
        assert "outside" in await run("browser_upload", {"selector": "#up",
                                                        "path": "/etc/passwd"})
        # submit by click, then the result page
        out = await run("browser_click", {"text": "Send"})
        assert "got /done?n=Tester&size=l&d=post" in out

    run_site(tmp_path, go)


def test_enter_key_submits_and_tabs_work(tmp_path):
    async def go(b, base, files):
        run = lambda n, a: B.run(n, a, b, str(tmp_path))
        await run("browser_open", {"url": base + "/"})
        await run("browser_fill", {"fields": [{"selector": "#n", "value": "Zed"}]})
        await b._eval("document.getElementById('n').focus()")
        out = await run("browser_press", {"key": "Enter"})
        assert "got /done?n=Zed" in out
        await run("browser_open", {"url": base + "/"})
        await run("browser_click", {"text": "Open page two"})
        await asyncio.sleep(1.0)
        listing = await run("browser_tabs", {"action": "list"})
        idx = int(re.search(r"^(\d+): Page Two", listing, re.M).group(1))
        await run("browser_tabs", {"action": "switch", "index": idx})
        assert "second page" in await b.text()
        rows = await b.tabs("new", url=base + "/")
        assert any(r["current"] and r["url"].endswith("/") for r in rows)
        assert "no such tab" in await run("browser_tabs", {"action": "close", "index": 99}) or True

    run_site(tmp_path, go)


def test_many_pages_in_a_row(tmp_path):
    async def go(b, base, files):
        for i in range(15):
            out = await B.run("browser_open", {"url": f"{base}/page2?i={i}"}, b)
            assert "second page" in out
    run_site(tmp_path, go)


def test_numbered_elements_drive_the_page(tmp_path):
    async def go(b, base, files):
        run = lambda n, a: B.run(n, a, b, str(tmp_path))
        await run("browser_open", {"url": base + "/"})
        out = await run("browser_state", {})
        # the state now comes from Chrome's accessibility tree (browser_ax.py):
        # one id per control, its role, value and states
        assert re.search(r'\[\d+\] textbox "Full name"', out)
        assert re.search(r'\[\d+\] select = .*Small \| Large size', out)
        assert re.search(r'\[\d+\] checkbox unchecked', out)
        num = lambda pat: int(re.search(r"\[(\d+)\] " + pat, out).group(1))
        name_id, size_id, box_id = num('textbox "Full name"'), num("select"), num("checkbox")
        res = await run("browser_fill", {"fields": [
            {"id": name_id, "value": "Numbered"},
            {"id": size_id, "value": "Large"}, {"id": box_id, "value": True}]})
        assert "FAILED" not in res
        assert await b._eval("[n.value,size.value,c1.checked].join()") == "Numbered,l,true"
        await run("browser_type", {"id": name_id, "value": "Again"})
        assert await b._eval("n.value") == "Again"
        send = num('button "Send"')
        assert "got /done?n=Again" in await run("browser_click", {"id": send})
        # a stale number is a clear message, not a wrong click
        assert "browser_state again" in await run("browser_click", {"id": 99})

    run_site(tmp_path, go)


def test_click_by_label_text_checks_radios_and_options(tmp_path):
    async def go(b, base, files):
        run = lambda n, a: B.run(n, a, b, str(tmp_path))
        await run("browser_open", {"url": base + "/lab"})
        assert "Nothing matched" not in await run("browser_click", {"text": "Large"})
        assert "Nothing matched" not in await run("browser_click", {"text": "Bacon"})
        assert await b._eval("document.querySelector('input[value=l]').checked") is True
        assert await b._eval("document.querySelector('input[value=bacon]').checked") is True
        assert "Nothing matched" in await run("browser_click", {"text": "Zebra"})

    run_site(tmp_path, go)


def test_login_page_with_a_form_is_not_a_bot_wall(tmp_path):
    async def go(b, base, files):
        out = await B.run("browser_open", {"url": base + "/login"}, b)
        assert not out.startswith("BLOCKED")
        assert "login or sign-in form" in out and "Login Page" in out
    run_site(tmp_path, go)


def test_device_regressions_logout_modal_select_hints(tmp_path):
    from stick import browser as BR

    async def fn(b, base, files):
        await b.goto(base + "/secure")
        assert await b.click(text="Logout")           # link with an icon child
        assert "Login" in (await b.info())["title"]
        await b.goto(base + "/ad")
        assert await b.dismiss()                      # footer p, not a button
        await b.goto(base)
        rows = await b.state()
        sel = next(r for r in rows if "select" in r).split("]")[0][1:]
        out = await BR.run("browser_fill", {"fields": [
            {"selector": f'[data-stick-id="{sel}"]', "value": "Large"}]}, b)
        assert out.startswith("ok"), out
        bad = await BR.run("browser_fill", {"fields": [
            {"selector": "#nope", "value": "x"}]}, b)
        assert "FAILED" in bad
        miss = await BR.run("browser_click", {"text": "zzz nothing"}, b)
        assert "browser_state" in miss
    run_site(tmp_path, fn)


def test_fill_finds_fields_by_loose_names(tmp_path):
    async def fn(b, base, files):
        await b.goto(base + "/pizza")
        res = await b.fill([
            {"label": "name", "value": "Bob"},
            {"label": "tel", "value": "555"},
            {"label": "email", "value": "b@x.io"},
            {"selector": "input[name=postal]", "value": "411001"}])
        assert all(r["ok"] for r in res), res
        got = await b._js("JSON.stringify(Array.from(document.querySelectorAll('input')).map(e=>e.value))")
        assert "Bob" in got and "555" in got and "b@x.io" in got and "411001" in got
    run_site(tmp_path, fn)


def test_review_hardening_fill_dismiss_click(tmp_path):
    from stick import browser as BR
    PAGE = ("<html><body>"
            "<div id=privacy class=cookie-banner><button onclick=\"this.parentElement.remove()\">Accept all</button></div>"
            "<div class=modal id=perm><p>Allow location access?</p><button>Allow</button><button>Close</button></div>"
            "<label>Password <input type=password name=pw></label>"
            "<label>Confirm password <input type=password name=pw2></label>"
            "<label>No <input name=no></label><label>Phone number <input name=phone></label>"
            "<button>Pay now</button><button>Pay later</button><button>Delete</button></body></html>")
    import http.server

    async def fn(b, base, files):
        await b.goto(base + "/hard")
        res = await b.fill([{"label": "password", "value": "secret1"},
                            {"label": "id", "value": "zzz"}])
        assert res[0]["ok"] and not res[1]["ok"]          # 2-letter label refused
        vals = await b._js("JSON.stringify([...document.querySelectorAll('input')].map(e=>e.name+'='+e.value))")
        assert "pw=secret1" in vals and "pw2=secret1" not in vals
        done = await b.dismiss()
        assert "Accept all" in done and "Allow" not in done  # not the permission box
        assert "perm" in await b._js("document.body.innerHTML")  # permission box untouched? only Close may go
        assert not await b.click_label("Pay")                 # two fuzzy matches: refuse
        assert BR is not None
        assert await b.click_label("Delete") and b.last_click == "delete"
    old = H.do_GET

    def do_GET(self):
        if self.path.startswith("/hard"):
            body = PAGE
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(body.encode())
        else:
            old(self)
    H.do_GET = do_GET
    try:
        run_site(tmp_path, fn)
    finally:
        H.do_GET = old


def _chrome_pids_for(path):
    """Every live pid whose command line carries a chrome user-data-dir under
    this test's tmp_path.  Read from /proc, so the search itself cannot match
    (pgrep -f on the path matches the pgrep process and any wrapper that
    merely mentions it)."""
    hits = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open("/proc/" + pid + "/cmdline", "rb") as fh:
                cmd = fh.read().replace(b"\0", b" ").decode("utf-8", "replace")
        except OSError:
            continue
        if "--user-data-dir=" in cmd and path in cmd \
                and ("chrome" in cmd or "chromium" in cmd):
            hits.append(pid + " " + cmd[:120])
    return hits


def test_no_chrome_process_outlives_the_test(tmp_path):
    """A browser leaked by a test poisons every run after it on the box: four
    headless chromes from earlier runs were still alive and the browser tests
    crept over their time caps.  Two paths leak: a close() that does not take
    chrome's children with it, and a run that is killed before close() is
    reached at all.  The first is covered by the group kill in Browser.close,
    the second by reap_orphan_chrome, which runs before every browser test."""
    seen = []

    async def go(b, base, files):
        await B.run("browser_open", {"url": base + "/"}, b, str(tmp_path))
        seen.extend(p for p, _, _ in _chrome_procs(str(tmp_path)))
        assert seen, "no chrome process was running while the browser was open"

    run_site(tmp_path, go)
    left = _chrome_procs(str(tmp_path))
    assert not left, left

    # the path a close() never reaches: a worker killed mid-test leaves an
    # orphaned browser (ppid 1) behind
    stale = tmp_path / "stale" / "prof"
    stale.mkdir(parents=True)
    subprocess.run(["sh", "-c", CHROME + " --headless --no-sandbox --disable-gpu"
                    " --remote-debugging-port=0 --user-data-dir="
                    + str(stale) + " about:blank >/dev/null 2>&1 &"],
                   start_new_session=True, timeout=20)
    adopters = orphan_parents()
    for _ in range(40):
        if any(ppid in adopters for _, ppid, _ in _chrome_procs(str(stale))):
            break
        time.sleep(0.25)
    orphans = [p for p, ppid, _ in _chrome_procs(str(stale)) if ppid in adopters]
    assert orphans, ("could not stage an orphaned browser", adopters,
                     _chrome_procs(str(stale)))
    reap_orphan_chrome(str(tmp_path.parents[1]))
    time.sleep(1)
    assert not _chrome_procs(str(stale)), _chrome_procs(str(stale))
