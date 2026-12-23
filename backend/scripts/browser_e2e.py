import asyncio, sys, time, os, shutil
sys.path.insert(0, os.path.expanduser("~/solus"))
from stick import browser as B
R = []
def rec(n, ok, note=""):
    R.append((n, ok, note)); print(("PASS " if ok else "FAIL ") + n, note[:150], flush=True)
async def main():
    shutil.rmtree("/tmp/e2e/prof", ignore_errors=True); shutil.rmtree("/tmp/e2e/dl", ignore_errors=True)
    b = B.Browser(endpoint="http://127.0.0.1:9333", profile_dir="/tmp/e2e/prof",
                  download_dir="/tmp/e2e/dl", upload_roots=["/tmp/e2e/files"])
    run = lambda n, a: B.run(n, a, b, "/tmp/e2e")
    try:
        # forms: text, radio, checkbox, textarea, submit, multi-field
        out = await run("browser_open", {"url": "https://httpbin.org/forms/post"})
        rec("open", "Customer name" in out, out[:60])
        out = await run("browser_fill", {"fields": [
            {"selector": "input[name=custname]", "value": "Tester"},
            {"label": "Telephone", "value": "555-1234"},
            {"selector": "input[name=custemail]", "value": "c@example.com"},
            {"selector": "input[name=size]", "value": "large"},
            {"selector": "input[name=topping][value=bacon]", "value": True},
            {"selector": "input[name=topping][value=cheese]", "value": True},
            {"selector": "textarea[name=comments]", "value": "ring the bell"}]})
        rec("fill text/radio/checkbox/textarea", "FAILED" not in out, out.replace("\n"," | "))
        out = await run("browser_click", {"text": "Submit order"})
        rec("submit form", "Tester" in out and "bacon" in out and "large" in out, out[:200].replace("\n"," "))
        # select, checkbox page
        await run("browser_open", {"url": "https://the-internet.herokuapp.com/dropdown"})
        out = await run("browser_fill", {"fields": [{"selector": "#dropdown", "value": "Option 2"}]})
        v = await b._eval("document.querySelector('#dropdown').value")
        rec("select", v == "2", f"{out!r} value={v}")
        await run("browser_open", {"url": "https://the-internet.herokuapp.com/checkboxes"})
        await run("browser_fill", {"fields": [{"selector": "#checkboxes input:nth-of-type(1)", "value": True},
                                              {"selector": "#checkboxes input:nth-of-type(2)", "value": False}]})
        st = await b._eval("Array.from(document.querySelectorAll('#checkboxes input')).map(x=>x.checked).join()")
        rec("checkbox on/off", st == "true,false", st)
        # login with saved session semantics
        await run("browser_open", {"url": "https://the-internet.herokuapp.com/login"})
        out = await run("browser_fill", {"fields": [{"label": "Username", "value": "tomsmith"},
                       {"label": "Password", "value": "SuperSecretPassword!"}], "submit": True})
        rec("login submit", "Secure Area" in out, out[-120:].replace("\n"," "))
        # session persists to the next page + profile saved
        await run("browser_open", {"url": "https://the-internet.herokuapp.com/secure"})
        t = await b.text()
        rec("session persists across pages", "Secure Area" in t, t[:60])
        await run("browser_open", {"url": "https://practicetestautomation.com/practice-test-login/"})
        out = await run("browser_fill", {"fields": [{"selector": "#username", "value": "student"},
                       {"selector": "#password", "value": "Password123"}]})
        out = await run("browser_click", {"selector": "#submit"})
        rec("login demo 2 (click submit)", "Logged In Successfully" in out, out[:100].replace("\n"," "))
        # dynamic content
        await run("browser_open", {"url": "https://the-internet.herokuapp.com/dynamic_loading/2"})
        await run("browser_click", {"selector": "#start button"})
        out = await run("browser_wait", {"text": "Hello World!", "seconds": 15})
        rec("wait dynamic content", "Hello World!" in out and not out.startswith("Timed out"), out[:80].replace("\n"," "))
        # dialog
        await run("browser_open", {"url": "https://the-internet.herokuapp.com/javascript_alerts"})
        out = await run("browser_click", {"text": "Click for JS Confirm"})
        await asyncio.sleep(0.5)
        t = await b.text()
        rec("js dialog auto-accepted", "You clicked: Ok" in t, t[-60:].replace("\n"," "))
        # key press
        await run("browser_open", {"url": "https://the-internet.herokuapp.com/key_presses"})
        await b._eval("document.querySelector('#target').focus()")
        out = await run("browser_press", {"key": "Tab"})
        rec("real key press", "TAB" in out, out[-60:].replace("\n"," "))
        # upload
        await run("browser_open", {"url": "https://the-internet.herokuapp.com/upload"})
        out = await run("browser_upload", {"selector": "#file-upload", "path": "/tmp/e2e/files/hello.txt"})
        out2 = await run("browser_click", {"selector": "#file-submit"})
        rec("file upload", "hello.txt" in out2, out2[:100].replace("\n"," "))
        out = await run("browser_upload", {"selector": "#file-upload", "path": "/etc/passwd"})
        rec("upload outside roots refused", "outside" in out, out)
        # tabs
        await run("browser_open", {"url": "https://the-internet.herokuapp.com/windows"})
        await run("browser_click", {"text": "Click Here"})
        await asyncio.sleep(1.5)
        out = await run("browser_tabs", {"action": "list"})
        rec("popup tab visible", out.count("\n") >= 1, out.replace("\n", " | "))
        import re
        m = re.search(r"^(\d+): New Window", out, re.M)
        if m:
            await run("browser_tabs", {"action": "switch", "index": int(m.group(1))})
        t = await b.text()
        rec("switch to new tab", "New Window" in t, t[:40])
        out = await run("browser_tabs", {"action": "new", "url": "https://httpbin.org/get"})
        rec("open new tab", "httpbin.org/get" in out, out.replace("\n"," | "))
        # download
        await run("browser_open", {"url": "https://the-internet.herokuapp.com/download"})
        links = await b.links()
        dl = [u for t_, u in links if u.endswith(".txt")]
        if dl:
            await b._eval(f"window.location.href={B._js_str(dl[0])}")
        out = await run("browser_downloads", {"seconds": 10})
        rec("download", "bytes" in out, out)
        # screenshots
        fn = await run("browser_screenshot", {"full": True})
        rec("screenshot", os.path.exists("/tmp/e2e/" + fn) and os.path.getsize("/tmp/e2e/" + fn) > 1000, fn)
        # cookie banner
        await b._eval("document.body.insertAdjacentHTML('beforeend','<div id=\"cookie-banner\" style=\"position:fixed;bottom:0\"><p>We use cookies</p><button onclick=\"this.parentElement.remove()\">Accept all</button></div>')")
        out = await run("browser_dismiss", {})
        gone = await b._eval("!document.getElementById('cookie-banner')")
        rec("cookie banner dismissed", gone, out)
        # scroll
        await run("browser_open", {"url": "https://the-internet.herokuapp.com/infinite_scroll"})
        n0 = await b._eval("document.querySelectorAll('.jscroll-added').length")
        for _ in range(4):
            await run("browser_scroll", {"direction": "bottom"}); await asyncio.sleep(0.6)
        n1 = await b._eval("document.querySelectorAll('.jscroll-added').length")
        rec("scroll loads lazy content", n1 > n0, f"{n0}->{n1}")
        # many pages in a row
        t0 = time.time(); ok = 0
        for i in range(25):
            o = await run("browser_open", {"url": f"https://httpbin.org/anything/{i}"})
            ok += f"/anything/{i}" in o
        rec("25 pages in a row", ok == 25, f"{ok}/25 in {time.time()-t0:.0f}s")
    finally:
        await b.close()
    print("\nSUMMARY", sum(1 for r in R if r[1]), "/", len(R))
asyncio.run(main())
