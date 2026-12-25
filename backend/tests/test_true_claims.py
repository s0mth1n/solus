"""A reply may only say what the app did.

Two defects from acceptance testing (12-16), one theme: the app can tell him
something that is not true.

  * `request_secret` sat in the front's tool list but belonged to no toolset
    group, so the front - which always runs with the default groups - could
    not run it, and the refusal told the model to use a group that does not
    contain it. A tool that is advertised and impossible is worse than no
    tool: the model calls it, fails, and then says what it meant to do.

  * When it failed, the model said "I've asked for that in a link." and
    nothing in the app checked the words against the app's own record. He
    waits for a link that was never created. The fix is the class, not the
    sentence: a claim about a link, a file, a message, a save or a reminder
    has to have the record behind it, or the reply is replaced with the
    truth.

Every test here goes through the real front door (`app.handle`), so the
schema, the toolset gate, the tool, the guard and the send are all in the
path - the defect was in the seams between them, not in any one of them.
"""
import json

from stick import consent

from test_core import make_app, run


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def _last(app):
    got = _texts(app)
    assert got, "nothing was said to him"
    return got[-1]


def _traces(app):
    """Every trace line this app wrote, oldest first."""
    out = []
    try:
        with open(app._log_path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        pass
    return out


def _tool_result(app, tool):
    """The result string the model was handed for one tool call."""
    for row in reversed(_traces(app)):
        if row.get("event") == "tool_call" and row.get("tool") == tool:
            return str(row.get("result") or "")
    return ""


def _turn(tmp_path, script, mid=11, text="did you do it?"):
    """One owner message through the front door, with the mock model up for
    the whole turn (a stopped server is a provider outage, not a test)."""
    app, srv = make_app(tmp_path, script)
    try:
        run(app.handle({"text": text, "message_id": mid}))
    finally:
        srv.stop()
    return app


# ---- 1. the tool the front advertises has to be one it can run ----------

def test_request_secret_is_not_advertised_where_it_cannot_run(tmp_path):
    """The front always runs with the default groups, and its tool block has
    a 5k budget (test_worker_w3). request_secret fits neither: it belongs to
    no group, so the front could not call it, and the refusal pointed at
    `use_toolsets`, which cannot help because no group contains it. It is
    out of the front's schema now - the front delegates a secret ask - and
    always allowed, so the worker lane that advertises it can run it."""
    from stick import tools as T
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        fc = T.ToolContext(app.cfg, app.store)
        fc.enabled_toolsets = T.front_default_toolsets()
        fc.disabled_toolsets = None
        fc.front_admin_gate = True
        front = [t["function"]["name"]
                 for t in T.filter_tools(T.FRONT_TOOLS, fc)]
        assert "request_secret" not in front, \
            "the front advertises a tool it cannot run"
        # the lane that does advertise it can run it, under any pin
        wc = T.ToolContext(app.cfg, app.store)
        wc.is_worker = True
        wc.enabled_toolsets = {"web"}
        wc.toolset_ceiling = {"web"}
        assert T.tool_allowed("request_secret", wc)
        worker = [t["function"]["name"]
                  for t in T.filter_tools(T.WORKER_TOOLS, wc)]
        assert "request_secret" in worker
    finally:
        srv.stop()


def test_a_secret_request_with_no_public_link_is_answered_plainly(tmp_path):
    """No public link configured: he must be told plainly that nothing was
    sent and why, and must not be told a link is on its way."""
    script = {"front": [
        {"tool_calls": [("request_secret",
                         {"name": "SHOP_PW", "hosts": ["shop.example"],
                          "why": "to sign in"})]},
        # the model then claims the thing it meant to do
        {"content": "I've asked for that in a link."},
        # the light-turn backstop re-runs the claim (see _claim_reply)
        {"content": "I've asked for that in a link."}], "worker": []}
    app, srv = make_app(tmp_path, script)
    consent.configure(app.cfg.data_dir, "", 900)     # no public link
    try:
        run(app.handle({"text": "ask me for the shop password, not here",
                        "message_id": 21}))
    finally:
        srv.stop()

    said = _last(app)
    low = said.lower()
    assert "in a link" not in low, said
    assert "no public link" in low, said
    # the tool itself ran and refused honestly: the model was never handed
    # the toolset gate's advice, which cannot work
    result = _tool_result(app, "request_secret")
    assert result, "the tool never ran in the front lane"
    assert "disabled for this task" not in result, result
    assert "no public link" in result.lower(), result
    # and no gate was left behind pretending a link exists
    assert [g for g in consent.open_gates() if g.get("kind") == "secret"] == []


def test_a_secret_request_with_a_public_link_creates_the_gate(tmp_path):
    """A public link configured: the gate is created, the link is sent, and
    a reply that says so is true, so it stands."""
    script = {"front": [
        {"tool_calls": [("request_secret",
                         {"name": "SHOP_PW", "hosts": ["shop.example"],
                          "why": "to sign in"})]},
        {"content": "Sent you a one-time link to save SHOP_PW."},
        # the light-turn backstop re-runs the claim (see _claim_reply)
        {"content": "Sent you a one-time link to save SHOP_PW."}],
        "worker": []}
    app, srv = make_app(tmp_path, script)
    app.cfg.public_base_url = "https://stick.test"
    consent.configure(app.cfg.data_dir, "https://stick.test", 900)
    try:
        run(app.handle({"text": "ask me for the shop password, not here",
                        "message_id": 22}))
    finally:
        srv.stop()

    gates = [g for g in consent.open_gates() if g.get("kind") == "secret"]
    assert len(gates) == 1, gates
    assert gates[0]["secret_name"] == "SHOP_PW"
    assert gates[0]["hosts"] == ["shop.example"]
    assert any("https://stick.test/s/" in b for b in _texts(app))
    said = _last(app)
    assert "one-time link" in said, said
    assert "did not" not in said.lower() and "no link" not in said.lower()


# ---- 2. a claim with no record behind it is replaced -------------------

def _claim_reply(tmp_path, claim, mid=31):
    # TWO STEPS, NOT ONE (12-17): the front answers as a light turn, the
    # light-turn backstop (agent.py:23342) re-runs a light answer that claims
    # an action, and a lane with one step hands the re-run the mock's default
    # "?" - a void reply, dropped, and the turn ends on the last-resort line
    # instead of the guard's correction. The claim has to be there for both
    # calls, which is the shape a real model produces.
    return _last(_turn(tmp_path, {"front": [{"content": claim},
                                            {"content": claim}],
                                  "worker": []}, mid=mid))


def test_a_link_claim_with_no_request_is_replaced(tmp_path):
    said = _claim_reply(
        tmp_path, "I've sent you the link - type the password there.")
    low = said.lower()
    assert "sent you the link" not in low, said
    assert "no public link" in low or "no link" in low, said


def test_a_file_claim_with_no_file_sent_is_replaced(tmp_path):
    said = _claim_reply(tmp_path, "I've sent you the PDF with both options.")
    low = said.lower()
    assert "sent you the pdf" not in low, said
    assert "no file" in low or "nothing was sent" in low, said


def test_a_message_claim_with_no_send_is_replaced(tmp_path):
    said = _claim_reply(
        tmp_path, "I've emailed Ravi the details and he has them now.")
    low = said.lower()
    assert "emailed ravi" not in low, said
    assert "nothing was sent" in low, said


def test_a_save_claim_with_no_write_is_replaced(tmp_path):
    said = _claim_reply(tmp_path, "I've saved the report to out/q3.pdf.")
    low = said.lower()
    assert "saved the report" not in low, said
    assert "not saved" in low or "did not save" in low, said


def test_a_reminder_claim_with_no_reminder_is_replaced(tmp_path):
    said = _claim_reply(tmp_path, "I've set a reminder for 6pm.")
    low = said.lower()
    assert "set a reminder" not in low, said
    assert "reminder" in low and ("did not" in low or "unchanged" in low), said


# ---- 3. the guard leaves honest words alone ----------------------------

def test_a_plain_answer_keeps_its_words(tmp_path):
    plain = "The capital of France is Paris, and it has been since 987."
    assert _claim_reply(tmp_path, plain) == plain


def test_a_promise_to_send_is_not_a_claim_of_having_sent(tmp_path):
    promise = "Give me the login name and I'll send you a link for the password."
    assert _claim_reply(tmp_path, promise) == promise


def test_a_reply_that_describes_the_app_is_not_a_claim(tmp_path):
    desc = ("The app saves the secret on a page of its own, so a link is "
            "only created once a public URL is set.")
    assert _claim_reply(tmp_path, desc) == desc
