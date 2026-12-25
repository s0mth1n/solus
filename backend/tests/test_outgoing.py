"""One funnel for every text that leaves for him.

Five guards added in five places means a text can leave with four of the five
applied and nobody able to say which order they ran in. This file holds the
funnel to its promises: a stated order, each guard seeing the last one's
output, one registration to add a guard, no change to a text nobody has
anything to say about, and no send path that goes around it.
"""
import ast
import glob
import os

import pytest

from stick import outgoing, scoreline
from test_core import make_app, run

#: The stated order, rewritten deliberately when the funnel gained a sixth
#: guard (main 12-16): tool_failure runs last, after every guard that edits the
#: text, because it is the one that appends a sentence about what the turn
#: could not do - and it must read the text those guards produced, not the one
#: the model wrote. It is also the only guard that consumes state (the turn's
#: recorded tool failures), which is why it belongs at the end where a later
#: guard cannot rewrite the line it just added.
# second_person runs FIRST: "the user asked for the 6am one" has to become
# "You asked..." before anything downstream reads the sentence, and the
# wrapper strip has no opinion about a pronoun. third_person_opening runs LAST
# because it only counts and never edits, so it sees the text that will leave.
EXPECTED = ["second_person", "untrusted_tags", "ids", "date_conflict",
            "claim", "run_claims", "score", "display", "tool_failure",
            "third_person_opening"]


def _score() -> str:
    """The matrix's own figure: the score moves when a row is fixed, so no
    test pins it."""
    return f'{scoreline.stored()["score"]:.1f}'


def _app(tmp_path):
    return make_app(tmp_path, {"front": [], "worker": []})


def _last(app):
    return [b for k, b in app.tg.sent if k == "text"][-1]


# ---------- the order ----------

def test_the_guards_run_in_the_stated_order():
    assert outgoing.order() == EXPECTED


def test_each_guard_sees_what_the_last_one_produced():
    seen = []

    def first(text, ctx):
        seen.append(("first", text))
        return text + " [first]"

    def second(text, ctx):
        seen.append(("second", text))
        return text + " [second]"

    outgoing.register("t_first", first, before="score")
    outgoing.register("t_second", second, before="score")
    try:
        out, changed = outgoing.apply("start")
    finally:
        outgoing.unregister("t_first")
        outgoing.unregister("t_second")
    assert changed == ["t_first", "t_second"]
    assert out == "start [first] [second]"
    # the second guard saw the first guard's output, not the original
    assert seen == [("first", "start"), ("second", "start [first]")]


def test_one_registration_is_the_whole_change():
    def shout(text, ctx):
        return text.replace("quiet", "LOUD")

    outgoing.register("t_shout", shout, kinds=("text", "caption"))
    try:
        assert outgoing.order()[-1] == "t_shout"
        assert outgoing.apply("a quiet word")[0] == "a LOUD word"
        assert outgoing.apply("a quiet word", kind="caption")[0] == "a LOUD word"
        # a card carries a command and is not in this guard's kinds
        assert outgoing.apply("a quiet word", kind="card")[0] == "a quiet word"
    finally:
        outgoing.unregister("t_shout")
    assert "t_shout" not in outgoing.order()


def test_a_guard_that_raises_never_costs_him_the_text():
    def broken(text, ctx):
        raise RuntimeError("guard is broken")

    outgoing.register("t_broken", broken)
    try:
        out, changed = outgoing.apply("still here")
    finally:
        outgoing.unregister("t_broken")
    assert out == "still here" and changed == []


def test_a_text_no_guard_touches_comes_out_unchanged():
    text = "Fare Rs 4,800 on 2026-12-18, page 12 of 100, 3 of 5 rows checked."
    out, changed = outgoing.apply(text)
    assert out == text and changed == []


def test_a_card_does_not_get_the_id_scrubber():
    """A card carries a command verbatim; "#12" in it is part of the
    command, not our bookkeeping."""
    text = "Run: rm -rf /tmp/build #12"
    assert outgoing.apply(text, kind="card")[0] == text


# ---------- the funnel in the live path ----------

def test_one_text_trips_two_guards_and_both_are_applied(tmp_path):
    app, srv = _app(tmp_path)
    try:
        run(app._say("Task #42 is done. The project scores 52 out of 100."))
    finally:
        srv.stop()
    text = _last(app)
    assert "#42" not in text and "your task" in text.lower(), text   # ids
    assert "52 out of 100" not in text and f"{_score()} out of 100" in text, text
    assert "not fresh" in text, text                                  # score


def test_a_caption_goes_through_the_same_funnel(tmp_path):
    app, srv = _app(tmp_path)
    f = tmp_path / "r.txt"
    f.write_text("x")
    try:
        run(app._say_document(str(f), caption="The score is 52 out of 100."))
    finally:
        srv.stop()
    assert f"{_score()} out of 100" in app.tg.captions[-1]


def test_a_card_goes_through_the_same_funnel(tmp_path):
    app, srv = _app(tmp_path)
    try:
        run(app._say("Project score: 52 out of 100.", buttons=[("Ok", "a")]))
    finally:
        srv.stop()
    assert f"{_score()} out of 100" in _last(app)


# ---------- nobody goes around it ----------

def _package_sources():
    """Every module in the package, not only agent.py.

    The funnel was the only door in one file; a send added in a second file
    went round it without this test noticing, which is the same hole in a
    different place (main 12-16)."""
    root = os.path.dirname(scoreline.__file__)
    return sorted((os.path.basename(p), p) for p in
                  glob.glob(os.path.join(root, "*.py")))


def _calls_in(fn):
    """The calls directly in *fn*, not inside a function nested in it.

    A send written in a closure belongs to the closure: attributing it to the
    enclosing function as well reports one bypass twice (main 12-16)."""
    stack = list(getattr(fn, "body", []))
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                             ast.ClassDef, ast.Lambda)):
            continue
        if isinstance(node, ast.Call):
            yield node
        stack.extend(ast.iter_child_nodes(node))


_SEND_METHODS = ("send", "send_document", "send_photo", "send_album",
                 "send_voice")


def _tg_names(fn):
    """What this function calls the transport: `self.tg`, or an alias.

    `tg = getattr(self, "tg", None)` then `tg.send(line)` is the same door as
    `self.tg.send`, and the scan used to see only the second spelling, so
    agent.py's _poll_say went round the funnel with the ledger reading green
    (12-17). Any name bound from a getattr for "tg" counts, and so does the
    plain name `tg`, so a revert to the alias is caught."""
    names = {"tg"}
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign) and any(
                isinstance(c, ast.Constant) and c.value == "tg"
                for c in ast.walk(node.value)):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    names.add(t.id)
    return names


def _send_bypasses(modules):
    """The sends in *modules* that are not inside a funnel.

    Returned as (module, function, attr), keyed by file and function rather
    than line so a merge that shifts lines does not turn this red."""
    funnels = {"_say", "_say_document", "_say_photo", "_say_voice"}
    offenders = []
    for name, path in modules:
        with open(path, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            # the funnels are agent.py's; a function of the same name
            # elsewhere is not the door
            if name == "agent.py" and fn.name in funnels:
                continue
            aliases = _tg_names(fn)
            for node in _calls_in(fn):
                f = node.func
                if not isinstance(f, ast.Attribute) or \
                        f.attr not in _SEND_METHODS:
                    continue
                recv = f.value
                is_transport = (
                    (isinstance(recv, ast.Attribute) and recv.attr == "tg")
                    or (isinstance(recv, ast.Name) and recv.id in aliases))
                if not is_transport:
                    continue
                # a file with no caption carries no text
                if f.attr in ("send_photo", "send_album") \
                        and not node.keywords and len(node.args) <= 1:
                    continue
                hit = (name, fn.name, f.attr)
                if hit not in offenders:
                    offenders.append(hit)
    return offenders


def test_every_send_goes_through_the_funnel():
    """A path added later cannot skip the guards: any send that carries text
    has to be inside `_say` or one of the caption funnels, and the caption
    funnels have to come through `_caption`.

    Every module under stick/ is scanned, so the claim the name makes is
    about the package rather than about one file. It was about one file
    until now, and the send that went round the funnel lived in the other
    one (main 12-16). The scan also reads a local alias of self.tg, because
    the second bypass that went round the funnel was spelled that way."""
    modules = _package_sources()
    assert len(modules) > 10, len(modules)
    offenders = _send_bypasses(modules)
    # THESE ARE REAL BYPASSES, NOT EXEMPTIONS (main 12-16): a text sent from
    # one of them skips every guard and leaves no delivery row. Looking past
    # agent.py found them the first time the scan did; each needs its own
    # row, and until then this list is the debt, not a permission slip. A
    # sixth one fails here, and so does a fixed one nobody removed.
    #
    # KEYED BY FILE AND FUNCTION, NOT LINE: a merge that adds six lines above
    # a send moved one of these from 1773 to 1779 and turned this into a test
    # that goes red on drift rather than on a new bypass (main 12-16).
    known = sorted([
    ])
    found = sorted(offenders)
    assert found == known, {
        "new bypasses": [k for k in found if k not in known],
        "fixed but still listed": [k for k in known if k not in found],
    }
    # and the three that used to skip it call the funnel by name, so a revert
    # to a bare self.tg.send is caught here as well as by the scan above
    # (main 12-16)
    src = open(os.path.join(os.path.dirname(scoreline.__file__),
                            "agent.py"), encoding="utf-8").read()
    tree = ast.parse(src)
    per_fn = {}
    for fn in ast.walk(tree):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for node in ast.walk(fn):
                if isinstance(node, ast.Call) and isinstance(
                        node.func, ast.Attribute) and \
                        node.func.attr == "_say":
                    per_fn.setdefault(fn.name, True)
    for name in ("_say_boot_backup", "_say_boot_disk", "_worker"):
        assert per_fn.get(name), name
    # and the voice backstop calls the voice funnel by name (12-17): it
    # called tg.send_voice directly, which is how the scan above found it,
    # and a revert to that is caught here as well
    voice_callers = set()
    for fn in ast.walk(tree):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for node in ast.walk(fn):
                if isinstance(node, ast.Call) and isinstance(
                        node.func, ast.Attribute) and \
                        node.func.attr == "_say_voice":
                    voice_callers.add(fn.name)
    assert "_voice_backstop" in voice_callers, voice_callers
    # and every caption funnel goes through the one caption guard
    # the caption funnels pass the file they carry since 12-18, so the count
    # is on the call, not on its exact arguments
    assert src.count("self._caption(caption, guard_key") == 3, \
        src.count("self._caption(caption, guard_key")


def test_the_scan_catches_a_local_alias_of_the_transport(tmp_path):
    """A scan that cannot go red on the thing it was widened for is a green
    light, not a check. This probe is the shape agent.py had: an alias taken
    from getattr, then a send on the alias."""
    probe = tmp_path / "probe.py"
    probe.write_text(
        "class A:\n"
        "    async def poll(self, line):\n"
        "        tg = getattr(self, 'tg', None)\n"
        "        if tg is not None:\n"
        "            await tg.send(line)\n"
        "    async def other(self, line):\n"
        "        self.tg.send(line)\n",
        encoding="utf-8")
    assert sorted(_send_bypasses([("probe.py", str(probe))])) == [
        ("probe.py", "other", "send"), ("probe.py", "poll", "send")]


# ---------- the claim guard on a card and a caption ----------

class _Recorder:
    """A transport that keeps what it was given, buttons included."""

    def __init__(self):
        self.sent, self.captions = [], []

    async def send(self, text, reply_to=None, buttons=None):
        self.sent.append((text, buttons))
        return len(self.sent)

    async def send_document(self, path, caption="", name=None):
        self.captions.append(caption)
        return 1


def _unbacked(app, key):
    """The turn claimed a memory change the store never took."""
    app._claim_by_msg[key] = {"changed": False, "kind": "fact"}
    app._mem_before = None


def _recorded(app):
    rec = _Recorder()
    app.tg = rec
    return rec


def test_a_card_saying_what_he_never_said_is_corrected_and_keeps_its_command(
        tmp_path):
    app, srv = _app(tmp_path)
    rec = _recorded(app)
    cmd = "rm -rf /tmp/build && echo 'saved 12 files'"
    quoted = "> " + cmd
    card = "Saved that to memory.\n\nexact command:\n" + quoted
    try:
        _unbacked(app, 7)
        run(app._say(card, buttons=[("Approve", "ap:1")], guard_key=7,
                     verbatim=(quoted,)))
    finally:
        srv.stop()
    text, buttons = rec.sent[-1]
    # the claim is gone and the disclosure is there
    assert "Saved that to memory" not in text, text
    assert "did not save on my side" in text, text
    # the command is byte for byte, on its own line
    assert quoted in text, text
    assert ("\n" + quoted) in text, text
    # and the buttons are untouched
    assert buttons == [("Approve", "ap:1")]


def test_a_card_with_a_command_and_nothing_to_change_is_byte_identical(
        tmp_path):
    app, srv = _app(tmp_path)
    rec = _recorded(app)
    cmd = "rm -rf /tmp/build && echo 'saved 12 files'"
    quoted = "> " + cmd
    card = "Okay to run this?\nexact command:\n" + quoted
    try:
        _unbacked(app, 7)
        run(app._say(card, buttons=[("Approve", "ap:1")], guard_key=7,
                     verbatim=(quoted,)))
    finally:
        srv.stop()
    text, buttons = rec.sent[-1]
    assert text == card
    assert buttons == [("Approve", "ap:1")]


def test_a_caption_saying_what_he_never_said_is_corrected(tmp_path):
    app, srv = _app(tmp_path)
    rec = _recorded(app)
    f = tmp_path / "r.txt"
    f.write_text("x")
    try:
        _unbacked(app, 7)
        run(app._say_document(str(f), caption="Saved that to memory.",
                              guard_key=7))
    finally:
        srv.stop()
    assert "Saved that to memory" not in rec.captions[-1]
    assert "did not save on my side" in rec.captions[-1]


def test_a_caption_with_nothing_to_change_is_byte_identical(tmp_path):
    app, srv = _app(tmp_path)
    rec = _recorded(app)
    f = tmp_path / "r.txt"
    f.write_text("x")
    try:
        run(app._say_document(str(f), caption="Fare chart for Friday."))
    finally:
        srv.stop()
    assert rec.captions[-1] == "Fare chart for Friday."


def test_the_claim_guard_runs_exactly_once_per_text(tmp_path):
    app, srv = _app(tmp_path)
    _recorded(app)
    calls = []
    real = app._claim_guard

    def counted(text, reply_to=None):
        calls.append(text)
        return real(text, reply_to)

    app._claim_guard = counted
    try:
        run(app._say("A plain line with nothing to change."))
        run(app._say("Project score: 52 out of 100.", buttons=[("Ok", "a")]))
    finally:
        srv.stop()
    assert len(calls) == 2, calls      # one per text, card included


# ---------- a worker relaying a file ----------

class _Relay(_Recorder):
    """A transport that keeps documents, their captions and their names."""

    def __init__(self):
        super().__init__()
        self.docs = []

    async def send_document(self, path, caption="", name=None):
        self.docs.append((path, caption, name))
        self.captions.append(caption)
        return 1

    async def send_photo(self, path, caption="", reply_to=None):
        self.docs.append((path, caption, None))
        self.captions.append(caption)
        return 1


def _relay_app(tmp_path, key=7):
    app, srv = _app(tmp_path)
    rec = _Relay()
    app.tg = rec
    app._origin = lambda tid, pop=True: key
    _unbacked(app, key)
    f = tmp_path / "chart.txt"
    f.write_text("x")
    return app, srv, rec, str(f)


def test_a_relayed_caption_is_guarded_against_the_turn_that_asked(tmp_path):
    app, srv, rec, f = _relay_app(tmp_path)
    try:
        run(app._relay_worker_event(1, {"kind": "doc", "path": f,
                                        "caption": "Saved that to memory.",
                                        "name": "chart.txt"}))
    finally:
        srv.stop()
    assert rec.docs, "the file was held back"
    path, caption, name = rec.docs[-1]
    assert path == f and name == "chart.txt"       # the file still goes
    assert "Saved that to memory" not in caption, caption
    assert "did not save on my side" in caption, caption


def test_a_relayed_photo_caption_is_guarded_too(tmp_path):
    app, srv, rec, f = _relay_app(tmp_path)
    try:
        run(app._relay_worker_event(1, {"kind": "photo", "path": f,
                                        "caption": "Stored that for you."}))
    finally:
        srv.stop()
    assert rec.captions, "the photo was held back"
    assert "Stored that for you" not in rec.captions[-1]
    assert "did not save on my side" in rec.captions[-1]


def test_a_relayed_caption_with_nothing_to_change_is_identical(tmp_path):
    app, srv, rec, f = _relay_app(tmp_path)
    try:
        run(app._relay_worker_event(1, {"kind": "doc", "path": f,
                                        "caption": "Fare chart for Friday.",
                                        "name": "chart.txt"}))
    finally:
        srv.stop()
    assert rec.captions[-1] == "Fare chart for Friday."


def test_a_caption_with_no_turn_behind_it_gets_the_recordless_guards_only(
        tmp_path):
    app, srv = _app(tmp_path)
    rec = _Relay()
    app.tg = rec
    f = tmp_path / "r.txt"
    f.write_text("x")
    _unbacked(app, 7)          # a record exists, but no key reaches this one
    try:
        run(app._say_document(str(f), caption="Saved that to memory."))
        run(app._say_document(str(f), caption="The score is 52 out of 100."))
    finally:
        srv.stop()
    # no turn to read, so the claim is left alone and nothing is added
    assert rec.captions[0] == "Saved that to memory."
    # the guard that needs no record still runs
    assert f"{_score()} out of 100" in rec.captions[1]
