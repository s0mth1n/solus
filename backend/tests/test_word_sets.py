"""The word sets against how he actually types.

Taken from docs/chats/INS-CHATS.md (8,043 of his messages, 19 Sep to 9 Dec
2026). The misses were two shapes rather than a list of words, plus the
echoed verb and the bare number:

- a yes or a no with the thing to do after it ("yeah go ahead", "ok
  submit", "go ahead with it then");
- the one-word verb Instinct asked for by name ("Reply \"go\"", 'Say
  "push"', 'tell me "done"'), which is a yes only because the line asked;
- a bare "1" or "2" answering a numbered list.

Every case below is a real message of his, against the line Instinct wrote
to him.
"""
import asyncio
import json
import time

from test_core import make_app, run
from solus.agent import CHAT_SESSION, Solus


def _app(tmp_path, front=3):
    return make_app(tmp_path, {"front": [{"content": "MODEL ANSWER"}] * front,
                               "worker": [{"content": "done"}] * 4})


def _offer_app(tmp_path):
    app, srv = _app(tmp_path)
    tid = app.store.task_create(
        "One-page monsoon history PDF",
        "Write a one-page history of the monsoon in India as a PDF", 1)
    app.store.task_finish(tid, "interrupted", "restart", [])
    app.store.kv_set("rerun_offer", json.dumps([tid]))
    app.store.kv_set("rerun_offer_ts", str(time.time()))
    app.store.add_message(CHAT_SESSION, "assistant",
                          'I restarted before I started: "write a one-page '
                          "history of the monsoon\". Say the word and I'll "
                          "start it.")
    return app, srv, tid


def _send(app, text, mid=900):
    run(app.handle({"text": text, "message_id": mid}))
    run(asyncio.sleep(0.4))


def _monsoon(app):
    return sum("monsoon" in t["title"].lower() for t in app.store.tasks())


def test_a_yes_with_the_thing_to_do_is_a_yes(tmp_path):
    """"yeah go ahead", "ok submit", "go ahead with it then", "yes this is
    it": a leading yes token and then the rest. Against a pending offer each
    one starts the work."""
    for i, text in enumerate(["yeah go ahead", "ok submit",
                              "go ahead with it then", "yes this is it",
                              "yeah do it", "okay keep working"], 1):
        app, srv, _ = _offer_app(tmp_path / f"c{i}")
        _send(app, text)
        srv.stop()
        assert _monsoon(app) == 2, (text, [t["title"]
                                           for t in app.store.tasks()])


def test_the_strict_forms_still_work(tmp_path):
    for i, text in enumerate(["yes", "ok", "go ahead", "do it"], 1):
        app, srv, _ = _offer_app(tmp_path / f"s{i}")
        _send(app, text)
        srv.stop()
        assert _monsoon(app) == 2, text


def test_a_long_instruction_after_ok_is_still_an_instruction(tmp_path):
    """The cap: a yes that opens an instruction of its own does not swallow
    it. With an offer pending this is an instruction, not a yes, so the
    offered task is not silently restarted behind his back."""
    app, srv, _ = _offer_app(tmp_path)
    _send(app, "ok now make the ppt with the new numbers and send it")
    srv.stop()
    assert _monsoon(app) == 1, [t["title"] for t in app.store.tasks()]


def test_the_word_instinct_asked_for_is_honoured(tmp_path):
    """'Reply "go" to submit as is', 'Say "push" and I\'ll push', 'tell me
    "done"'. The word is a yes only because the last line asked for it."""
    for i, (ask, word) in enumerate([
            ('Reply "go" to submit as is, or send edits.', "go"),
            ('Say "push" and I\'ll push b958990 to main.', "push"),
            ("Once you approve it, tell me \"done\" and I'll finish.",
             "done"),
            ('Reply "send" and I\'ll send it.', "send")], 1):
        app, srv = _app(tmp_path / f"e{i}")
        app.store.add_message(CHAT_SESSION, "assistant", ask)
        assert app._is_yes(word) is True, (ask, word)
        srv.stop()


def test_a_bare_verb_is_not_a_yes_when_nothing_asked_for_it(tmp_path):
    """The other side of the echoed verb: "go" or "send" out of the blue is
    not a yes, and must not start an offer he was never offered."""
    app, srv = _app(tmp_path)
    app.store.add_message(CHAT_SESSION, "assistant",
                          "The report is in the folder.")
    for word in ("go", "send", "submit", "done"):
        assert app._is_yes(word) is False, word
    srv.stop()


def test_an_echoed_skip_is_a_no(tmp_path):
    app, srv = _app(tmp_path)
    app.store.add_message(CHAT_SESSION, "assistant",
                          'Say "skip" and I close it out.')
    assert app._is_no("skip") is True
    assert app._is_no("drop") is False          # nothing asked for "drop"
    srv.stop()


def test_good_is_an_acknowledgement(tmp_path):
    app, srv = _app(tmp_path)
    app.store.add_message(CHAT_SESSION, "assistant", "The pill is aligned now.")
    _send(app, "good")
    srv.stop()
    said = [t for k, t in app.tg.sent if k == "text"]
    assert not said, said            # an ack is a reaction, not a turn


def test_a_bare_number_answers_a_numbered_list(tmp_path):
    """His real reply: "1. Reopen the partly-fixed one ... 2. Send Jayesh a
    short thank-you reply?" -> "2"."""
    app, srv = _app(tmp_path)
    app.store.add_message(
        CHAT_SESSION, "assistant",
        "Two options: 1. Reopen the partly-fixed one (01a23b73) with a "
        "comment and screenshot? 2. Send Jayesh a short thank-you reply "
        "(cc Pradnya)?")
    assert app._numbered_pick("2") == 2
    assert app._numbered_pick("3") == 0
    _send(app, "2")
    srv.stop()
    said = [t for k, t in app.tg.sent if k == "text"]
    assert said == ["MODEL ANSWER"], said


def test_a_bare_number_with_no_list_is_not_a_pick(tmp_path):
    app, srv = _app(tmp_path)
    app.store.add_message(CHAT_SESSION, "assistant", "Sent the PDF.")
    assert app._numbered_pick("2") == 0
    srv.stop()


# ---- every no-side call site asks the one place (main 12-16) ----

# His real declines, counted in docs/chats/INS-CHATS.md. The strict _NO sees
# none of them; the prefix form sees them all, and before this row three call
# sites used the prefix form or _NO on its own instead of _is_no.
HIS_DECLINES = (
    ["leave it"] * 10 + ["leave it now"] * 2 + ["leave it then"] * 2
    + ["no need"] * 3 + ["no something else"] * 3
    + ["nah something else"] * 3 + ["nah leave it"] * 2
    + ["no"] * 4 + ["nah"] * 3
)


def test_every_decline_he_typed_is_a_no(tmp_path):
    app, srv = _app(tmp_path)
    for text in HIS_DECLINES:
        assert app._is_no(text) is True, text
    srv.stop()


def test_a_decline_ends_a_delete_hold(tmp_path):
    """The hold is the place where a lost no costs him something: he is
    asked to confirm a delete, he says "leave it", and the hold must close."""
    app, srv = _app(tmp_path)
    app.store.kv_set("pending_destructive", json.dumps(
        {"text": "delete the old drafts folder", "ts": time.time()}))
    _send(app, "leave it")
    srv.stop()
    said = [t for k, t in app.tg.sent if k == "text"]
    assert any("left everything as it is" in t for t in said), said
    assert app.store.kv_get("pending_destructive", "") == "", "hold still open"


def test_the_word_asked_for_closes_a_delete_hold(tmp_path):
    """'Say "skip" and I close it out' - the echoed no has to work here too."""
    app, srv = _app(tmp_path)
    app.store.kv_set("pending_destructive", json.dumps(
        {"text": "delete the old drafts folder", "ts": time.time()}))
    app.store.add_message(CHAT_SESSION, "assistant",
                          'Say "skip" and I close it out.')
    _send(app, "skip")
    srv.stop()
    said = [t for k, t in app.tg.sent if k == "text"]
    assert any("left everything as it is" in t for t in said), said
    assert app.store.kv_get("pending_destructive", "") == "", "hold still open"


def test_the_word_asked_for_confirms_a_delete_hold(tmp_path):
    """The yes side of the same hold: 'Reply "go" to confirm' and he answers
    "go". _YES_PLAIN does not carry "go", so the hold used to sit open."""
    app, srv = _app(tmp_path)
    app.store.kv_set("pending_destructive", json.dumps(
        {"text": "delete the old drafts folder", "ts": time.time()}))
    app.store.add_message(CHAT_SESSION, "assistant",
                          'Reply "go" to confirm and I will delete them.')
    _send(app, "go")
    srv.stop()
    said = [t for k, t in app.tg.sent if k == "text"]
    assert any("starting" in t.lower() for t in said), said
    assert app.store.kv_get("pending_destructive", "") == "", "hold still open"


# ---- the three places that must NOT widen (main 12-16) ----
#
# "yeah go ahead with the deck" is a yes AND an instruction. In the three
# places below the question is "is this message nothing but a yes", because
# a bare yes must not become a task, a duplicate or a revival. Each case
# here goes red if the strict pattern is swapped for _is_yes - which is the
# opposite bug from the one the rest of this file fixes.

YES_PLUS_INSTRUCTION = "yeah go ahead with the deck"


def test_the_two_questions_are_not_the_same_question(tmp_path):
    app, srv = _app(tmp_path)
    assert app._is_yes(YES_PLUS_INSTRUCTION) is True
    assert app._only_a_yes(YES_PLUS_INSTRUCTION) is False
    assert app._only_a_yes("yes") is True
    assert app._only_a_yes("ok submit") is False
    srv.stop()


def test_stale_words_are_read_from_a_yes_plus_an_instruction(tmp_path):
    """_stale_words: with a bare yes there are no words of his to compare, so
    it returns nothing. With a yes plus an instruction his words are there,
    and the old task's word is stale."""
    app, srv = _app(tmp_path)
    tid = app.store.task_create("deck", "make the deck", 1)
    app.store.task_finish(tid, "done", "ok", [])
    assert app._stale_words("deck", "", "yes") == set()
    assert app._stale_words("deck", "", "yeah go ahead with the slides") \
        == {"deck"}
    srv.stop()


def test_a_yes_plus_an_instruction_makes_its_task(tmp_path):
    """The delegate guard, end to end: the front model calls delegate_task
    with a title and brief drawn from his message. A bare yes is answered
    "Yes to what?"; a yes that carries an instruction makes its task. If the
    guard were widened to _is_yes this message would be swallowed."""
    app, srv = make_app(tmp_path, {
        "front": [{"tool_calls": [("delegate_task",
                                   {"title": "deck",
                                    "brief": "make the deck"})]},
                  {"content": "ok"}],
        "worker": [{"content": "done"}] * 2})
    _send(app, YES_PLUS_INSTRUCTION)
    srv.stop()
    titles = [t["title"] for t in app.store.tasks()]
    assert "deck" in titles, titles
    said = [t for k, t in app.tg.sent if k == "text"]
    assert not any("Yes to what" in t for t in said), said


def test_pre_dup_still_checks_a_yes_plus_an_instruction(tmp_path):
    """_pre_dup: a bare yes is never a duplicate (it is an answer). A yes that
    carries an instruction is his message, so it is compared like one - and
    the yes words are taken off first, or they count as content and an
    identical running task is started a second time."""
    txt = ("write a one page history of the monsoon in India as a PDF")
    for i, cur in enumerate(["yeah go ahead " + txt, "sure " + txt,
                             "ok " + txt], 1):
        app, srv = _app(tmp_path / f"d{i}")
        tid = app.store.task_create("monsoon history pdf", txt, 1)
        app.store.kv_set("origin_text", json.dumps({str(tid): txt}))
        assert app._pre_dup("yes", None) is None          # an answer, not a dup
        hit = app._pre_dup(cur, None)
        srv.stop()
        assert hit is not None and hit[0] == "running", (cur, hit)
