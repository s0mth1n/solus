"""solus.phone: the control path reports what the phone actually did, stops
on the screens that are the owner's to finish, and holds the screen awake
only as a lease that runs out.

The app on the phone answers every control call with {"done": bool} and
serves the screen as {"elements": [...], "package": "..."}; these tests
speak that same wire shape.
"""

import asyncio
import json

import pytest

from solus import phone
from solus.phone import PhoneTools, needs_owner, owner_app, secret_field


def run(c):
    return asyncio.run(c)


def node(text="", cls="android.widget.TextView", rid="", bounds=(0, 0, 100, 100),
         click=False, edit=False):
    return {"class": cls, "text": text, "id": rid, "clickable": click,
            "editable": edit, "bounds": list(bounds)}


PLAIN = {"nodes": [
    node("Inbox", bounds=(0, 0, 500, 100)),
    node("Archive", cls="android.widget.Button", click=True,
         bounds=(100, 1800, 300, 1900)),
    node("", cls="android.widget.EditText", rid="com.x:id/body", edit=True,
         bounds=(0, 200, 1000, 400)),
], "package": "com.android.settings"}

SIGN_IN = {"nodes": [
    node("Sign in to your account"),
    node("", cls="android.widget.EditText", rid="com.x:id/password",
         edit=True, bounds=(0, 200, 1000, 300)),
], "package": "com.android.chrome"}

CAPTCHA = {"nodes": [
    node("Verify you are human"),
    node("I'm not a robot", cls="android.widget.CheckBox", click=True,
         bounds=(0, 300, 400, 400)),
], "package": "com.android.chrome"}

VAULT = {"nodes": [
    node("Bitwarden", bounds=(0, 0, 500, 100)),
    node("Item", cls="android.widget.TextView", click=True,
         bounds=(0, 200, 500, 300)),
], "package": "com.x8bit.bitwarden"}


class FakeApp:
    """The app socket, with the tree and every method's reply rigged."""

    def __init__(self, tree=PLAIN, results=None):
        self.tree = tree
        self.results = results or {}
        self.calls = []
        self.srv = None

    async def _h(self, rd, wr):
        req = json.loads(await rd.readline())
        self.calls.append((req["method"], req["params"]))
        m = req["method"]
        if m == "tree":
            res = {"elements": self.tree["nodes"],
                   "package": self.tree.get("package", "")}
        else:
            res = self.results.get(m, {"done": True})
        out = {"id": req["id"], "ok": True, "result": res}
        wr.write((json.dumps(out) + "\n").encode())
        await wr.drain()
        wr.close()

    async def start(self):
        self.srv = await asyncio.start_server(self._h, "127.0.0.1", 0)
        return self.srv.sockets[0].getsockname()[1]


def with_app(coro_fn, tree=PLAIN, results=None):
    async def main():
        app = FakeApp(tree, results)
        port = await app.start()
        pt = PhoneTools(token_file="", port=port)
        try:
            return await coro_fn(pt, app)
        finally:
            app.srv.close()
    return run(main())


# ---------------------------------------- what the phone actually did

def test_a_tap_the_phone_refused_is_not_reported_as_tapped():
    async def go(pt, app):
        await pt.call("phone_tree")
        return await pt.call("phone_tap", {"ref": "e2"})
    out = with_app(go, results={"tap": {"done": False}})
    assert out.startswith("error:"), out
    assert "did not perform the tap" in out
    assert "did not change" in out


def test_a_tap_that_landed_is_reported_plainly():
    async def go(pt, app):
        await pt.call("phone_tree")
        return await pt.call("phone_tap", {"ref": "e2"})
    assert with_app(go) == "tapped e2"


def test_a_second_identical_tap_carries_a_hint():
    async def go(pt, app):
        await pt.call("phone_tree")
        first = await pt.call("phone_tap", {"ref": "e2"})
        second = await pt.call("phone_tap", {"ref": "e2"})
        return first, second
    first, second = with_app(go)
    assert first == "tapped e2"                  # no hint on the first
    assert second.startswith("tapped e2")
    assert "identical actions" in second


def test_typing_into_a_field_the_phone_refused_to_focus_is_not_typed():
    async def go(pt, app):
        await pt.call("phone_tree")
        out = await pt.call("phone_text", {"ref": "e3", "text": "hello"})
        return out, [m for m, _ in app.calls]
    out, calls = with_app(go, results={"tap": {"done": False}})
    assert out.startswith("error:") and "nothing was typed" in out
    assert "text" not in calls


# ------------------------------------- the screens that are his, not mine

def test_a_password_field_is_his_to_fill():
    async def go(pt, app):
        tree = await pt.call("phone_tree")
        tap = await pt.call("phone_tap", {"ref": "e2"})
        typed = await pt.call("phone_text", {"ref": "e2", "text": "hunter2"})
        return tree, tap, typed, [m for m, _ in app.calls]
    tree, tap, typed, calls = with_app(go, tree=SIGN_IN)
    assert "needs him: a password field" in tree
    assert tap.startswith("blocked:") and "password" in tap
    assert typed.startswith("blocked:") and "password" in typed
    assert "tap" not in calls and "text" not in calls


def test_a_captcha_is_not_solved_for_him():
    async def go(pt, app):
        await pt.call("phone_tree")
        out = await pt.call("phone_tap", {"ref": "e2"})
        return out, [m for m, _ in app.calls]
    out, calls = with_app(go, tree=CAPTCHA)
    assert out.startswith("blocked:") and "captcha" in out
    assert "tap" not in calls


def test_a_password_manager_is_not_driven():
    async def go(pt, app):
        tree = await pt.call("phone_tree")
        tap = await pt.call("phone_tap", {"ref": "e2"})
        launch = await pt.call("phone_launch", {"package": "com.x8bit.bitwarden"})
        return tree, tap, launch, [m for m, _ in app.calls]
    tree, tap, launch, calls = with_app(go, tree=VAULT)
    assert "tapped" not in tap and tap.startswith("blocked:")
    assert "passwords" in tap
    assert launch.startswith("blocked:") and "passwords" in launch
    assert "tap" not in calls and "launch" not in calls


def test_a_normal_screen_is_not_his():
    els = phone.RefTable()
    els.ingest(PLAIN)
    assert needs_owner(els.last.elements) == ""
    assert owner_app("com.android.settings") == ""
    assert owner_app("com.snapwork.hdfc") == "a banking or payments app"
    assert secret_field(els.last.elements[2]) is False     # the body field


# ------------------------------------------------- the screen-awake lease

def test_awake_lease_renews_while_in_use_and_expires_after(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(phone.time, "monotonic", lambda: clock[0])

    async def go(pt, app):
        out = []
        out.append(await pt.call("phone_awake", {"on": True}))
        clock[0] += 300
        out.append(await pt.call("phone_ping"))       # renews
        clock[0] += 300
        out.append(await pt.call("phone_ping"))       # renewed again
        clock[0] += 700                               # past the deadline
        out.append(await pt.call("phone_ping"))
        return out, [c for c in app.calls if c[0] == "awake"]

    async def main():
        app = FakeApp()
        port = await app.start()
        pt = PhoneTools(token_file="", port=port, awake_lease_s=600)
        try:
            return await go(pt, app)
        finally:
            app.srv.close()

    out, awake = run(main())
    assert "lease held for 10 minutes" in out[0]
    assert "ran out" not in out[1] and "ran out" not in out[2]
    assert "ran out" in out[3]
    assert awake[0] == ("awake", {"on": True, "enabled": True})
    assert awake[-1] == ("awake", {"on": False, "enabled": False})


def test_awake_off_releases_the_lease():
    async def go(pt, app):
        held = await pt.call("phone_awake", {"on": True})
        off = await pt.call("phone_awake", {"on": False})
        return held, off, [c for c in app.calls if c[0] == "awake"]
    held, off, awake = with_app(go)
    assert "lease held" in held
    assert off.startswith("awake lease released")
    assert awake[-1] == ("awake", {"on": False, "enabled": False})


def test_awake_lease_length_is_bounded():
    async def go(pt, app):
        return await pt.call("phone_awake", {"on": True, "minutes": 500})
    assert "lease held for 60 minutes" in with_app(go)


def test_launching_a_money_app_from_an_ordinary_screen_is_refused():
    """The launch target is checked before anything is opened, not only
    after the blocked app is already in front: the screen here is Settings,
    so the dispatch guard cannot be what refuses this."""
    async def go(pt, app):
        await pt.call("phone_tree")
        out = await pt.call("phone_launch", {"package": "com.snapwork.hdfc"})
        return out, [m for m, _ in app.calls]
    out, calls = with_app(go, tree=PLAIN)
    assert out.startswith("blocked:"), out
    assert "banking" in out
    assert "launch" not in calls
