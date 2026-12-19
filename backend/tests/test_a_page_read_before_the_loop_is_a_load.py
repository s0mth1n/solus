"""B13: a multistep page task whose last step fails keeps what it read.

The ask from the phone log: "Open <quotes page>, tell me the first quote, then
click Next and tell me the first quote on page 2, then go back to page 1."
"Open https://..." is opened in code before the loop (_prefetch_url), so page 1
loads outside the turn's own record of page loads. The loop then counted only
its own loads, and the page gate replaces the answer when "every page load this
turn failed". So when the last step was a load that did not happen (the model
reached for browser_back, which was not a tool then, and the door refused it;
browser_back is a real tool since 12-19, so the test uses browser_forward), the
only load on record was that failure: both quotes the model had read were
replaced with "Couldn't open the page: the page would not load."

The page the turn opened before the loop is a page load of this turn. Both
directions are pinned: a prefetch that loaded keeps the answer, and a prefetch
that failed, with nothing loaded after it, still gets the failure line.
"""
import json

from solus import browser as B, tools
from test_browser import FakeBridge, _CLEARTEXT
from test_core import make_app, run

P1 = "https://quotes.toscrape.com/js/"
ASK = (f"Open {P1} , tell me the first quote, then click Next and tell me "
       "the first quote on page 2, then go back to page 1.")
ANSWER = ("Page 1 starts with Einstein's quote about the world, page 2 with "
          "Marilyn Monroe's.")


def _turn(tmp_path, steps, broken=None, monkeypatch=None):
    async def no_fetch(args, ctx, app):          # hermetic: no network read
        return "error: offline"
    monkeypatch.setattr(tools, "_web_fetch", no_fetch)

    async def go():
        fb = FakeBridge()
        if broken:
            fb.broken[broken] = _CLEARTEXT
        await fb.start()
        app, srv = make_app(tmp_path, {"front": steps, "worker": []})
        (tmp_path / "arc_token").write_text("tok")
        app.cfg.data_dir = str(tmp_path)
        app.cfg.browser_bridge = f"127.0.0.1:{fb.port}"
        B.register(app)
        app._delegated_this_turn = app._seen_this_turn = False
        app._current_msg_id = None
        try:
            return await app._front_loop(ASK, False), srv.requests
        finally:
            srv.stop()
            await fb.stop()
    return run(go())


def test_a_refused_last_step_does_not_erase_what_the_turn_read(tmp_path,
                                                               monkeypatch):
    out, requests = _turn(tmp_path, [
        {"tool_calls": [("browser_state", {})]},
        {"tool_calls": [("browser_click", {"text": "Next"})]},
        # not a tool (browser_back became one on 12-19; forward still is
        # not, and it is still a page load the door refuses)
        {"tool_calls": [("browser_forward", {})]},
        {"content": ANSWER}], monkeypatch=monkeypatch)
    first = json.dumps(requests[0]["messages"])
    assert "already opened for you" in first             # page 1 was read
    results = [m["content"] for m in requests[-1]["messages"]
               if m.get("role") == "tool"]
    assert "nothing ran" in results[-1]                  # back was refused
    assert "Couldn't open" not in out, out
    assert "Monroe" in out, out


def test_a_prefetch_that_failed_still_gets_the_failure_line(tmp_path,
                                                            monkeypatch):
    out, _requests = _turn(tmp_path, [
        {"tool_calls": [("browser_open", {"url": P1})]},
        {"content": ANSWER}], broken=P1, monkeypatch=monkeypatch)
    assert out.startswith("Couldn't open"), out
