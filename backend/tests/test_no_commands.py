"""Two commands, Telegram only; everything else is plain words (F, 12-21).

The owner's rule: "Only /start and /help like instinct has on telegram only
for telegram as well". So the tree keeps exactly two names, and only the
Telegram menu shows them.

Six rules, six tests:

- the Telegram menu is /start and /help, and nothing else (on main it carried
  45 of the catalog's 48 names);
- the app has no commands at all - `_commands()` answers with an empty list,
  so no non-Telegram surface offers one;
- /help answers in plain words and names no command;
- a slash word is read as plain text: "/tasks" gets the same answer as
  "what's running?", the words after the slash are what the model is handed,
  and the command dispatcher is never entered;
- /start keeps its slash, because Telegram's Start button sends it;
- no reply tells him to type a slash word.

The last one is an absence, and an absence passes for the wrong reason more
often than not (#469: a test that asserts nothing is there passes when the
thing is there for another reason, or when the scan stopped looking). So it
runs its own scan over a planted line first and fails if the scan cannot see
that one.
"""
import ast
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_core import make_app, run  # noqa: E402

from solus import telegram  # noqa: E402
from solus.agent import Solus  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
AGENT_PY = os.path.join(os.path.dirname(HERE), "solus", "agent.py")


def _texts(app):
    return [str(b) for k, b in app.tg.sent if k == "text"]


def _said_to_the_model(srv):
    """The last user message the model was handed."""
    for body in reversed(srv.requests):
        for m in reversed(body.get("messages") or []):
            if m.get("role") == "user":
                return str(m.get("content") or "")
    return ""


def _turn(tmp_path, text, script, message_id=1):
    """One real app.handle turn against the scripted model."""
    app, srv = make_app(tmp_path, {"front": script, "worker": []})
    try:
        run(app.handle({"text": text, "message_id": message_id,
                        "chat_id": 555}))
        return app, srv
    except Exception:
        srv.stop()
        raise


def test_the_telegram_menu_is_start_and_help():
    """setup() registers exactly two commands with Telegram.

    Red on main: the same call carried 45 of the catalog's 48 names.
    """
    tg = telegram.Telegram("123:abc", [424242])
    calls = []

    async def _post(method, **kw):
        calls.append((method, kw.get("json") or {}))
        if method == "getMe":
            return {"id": 1, "is_bot": True, "username": "solus_bot"}
        return True

    tg._post = _post
    run(tg.setup())
    menus = [j for m, j in calls if m == "setMyCommands"]
    assert menus == [{"commands": [
        {"command": "start", "description": "Start here"},
        {"command": "help",
         "description": "What I can do, in plain words"}]}], (
        "the bot registers something other than /start and /help: %r"
        % (menus,))


def test_the_app_has_no_commands(tmp_path):
    """No non-Telegram surface has a command: the app's list is empty."""
    app, srv = _turn(tmp_path, "hello", [{"content": "Hi."}])
    try:
        assert app._commands() == {"commands": []}, app._commands()
        assert [c[0] for c in Solus.COMMANDS] == ["/start", "/help"], (
            Solus.COMMANDS)
    finally:
        srv.stop()


def test_help_names_no_command(tmp_path):
    """/help says what it can do and that plain words are enough.

    It listed the catalog's usage lines before F; a help that is a menu of
    commands is the one thing it must not be now.
    """
    app, srv = _turn(tmp_path, "/help", [{"content": "?"}])
    try:
        said = " ".join(_texts(app))
    finally:
        srv.stop()
    assert said, "no reply to /help"
    assert "/" not in said, said
    assert "plain words" in said.lower(), said


def test_a_slash_word_is_read_as_plain_text(tmp_path, monkeypatch):
    """"/tasks" is "tasks": the same answer, and no dispatch.

    Three things at once, because any one alone can be true for the wrong
    reason: the words after the slash are what the model is handed (not the
    slash word), the dispatcher is never entered, and the reply is the same
    reply the plain words get.
    """
    entered = []

    async def spy(self, text, item):
        entered.append(str(text))
        return False

    monkeypatch.setattr(Solus, "_command", spy)

    script = [{"tool_calls": [("work_state", {"kind": "tasks"})]},
              {"content": "Nothing is running."}]
    slash_dir = tmp_path / "slash"
    plain_dir = tmp_path / "plain"
    slash_dir.mkdir()
    plain_dir.mkdir()
    app, srv = _turn(slash_dir, "/tasks", list(script))
    try:
        slash = _texts(app)
        handed = _said_to_the_model(srv)
    finally:
        srv.stop()
    # NOT "what's running?" (F, 12-21, second pass): those words now have a
    # local door of their own - they answer the health readout, which is what
    # /status gave on main and what test_fixes pins - so they are no longer
    # the plain side of a test about the model's route. The twin has to be
    # words that reach the model, or this compares two different doors.
    app2, srv2 = _turn(plain_dir, "how are the tasks looking", list(script))
    try:
        plain = _texts(app2)
    finally:
        srv2.stop()

    assert handed == "tasks", (
        "the model was handed %r; a slash word is read as the words after "
        "the slash" % (handed,))
    assert not entered, (
        "the command dispatcher was entered for a slash word: %r" % (entered,))
    assert slash and slash == plain, (slash, plain)


def test_start_keeps_its_slash(tmp_path):
    """/start keeps its slash, and the catalog is the two Telegram names.

    Telegram's Start button sends it, so it is not a word he types and not a
    word the slash rule strips. Everything else is stripped, which is what the
    test above pins.
    """
    app, srv = _turn(tmp_path, "/start", [{"content": "Hello."}])
    try:
        assert [c[0] for c in Solus.COMMANDS] == ["/start", "/help"], (
            Solus.COMMANDS)
        assert _said_to_the_model(srv) == "/start", (
            "the slash was stripped from /start: %r"
            % (_said_to_the_model(srv),))
    finally:
        srv.stop()


#: a slash word that reads as a command he could type, then something that
#: makes it a hint: a placeholder, a pipe of choices, or the end of the line.
_HINT = re.compile(r"(?:^|[\s(])/[a-z][a-z-]*(?=[\s<\"']|$)")

#: the kept dispatcher: `_command` and the one method it alone reaches. Both
#: stay in the file (the plan keeps the function) and neither is reachable
#: from chat any more, so a string inside them cannot reach him. A name here
#: that grows a caller would make this exclusion a lie, so the callers are
#: checked below.
_KEPT = ("_command", "_approval_cmd")


def _hints(source):
    """[(line, text)] for every reply string that names a slash word.

    Docstrings are not replies, and a literal with no space in it is a path
    ("/models") rather than a sentence, so both are out. /start is the one
    command left, so naming it is not a hint to type something that is gone.
    """
    tree = ast.parse(source)
    docs = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                             ast.AsyncFunctionDef)):
            body = getattr(node, "body", [])
            if (body and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)):
                docs.add(id(body[0].value))
    kept = set()
    for node in ast.walk(tree):
        if (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name in _KEPT):
            kept.add((node.lineno, node.end_lineno))
    out = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Constant)
                and isinstance(node.value, str)):
            continue
        if id(node) in docs:
            continue
        line = getattr(node, "lineno", 0)
        if any(a <= line <= b for a, b in kept):
            continue
        value = node.value
        if " " not in value:
            continue
        for m in _HINT.finditer(value):
            if m.group(0).strip().startswith("/start"):
                continue
            out.append((line, value))
            break
    return out


def test_no_command_text_in_any_reply():
    """No reply tells him to type a slash word, and the scan can see one.

    The second half is the point: an absence that nothing could have found is
    not evidence. A planted line is run through the same scan, so a scan that
    stopped matching fails here instead of passing.
    """
    planted = 'await self._say("Usage: /project new <name>")\n'
    found = _hints(planted)
    assert found, ("the scan cannot see a command hint it was given, so its "
                   "silence on agent.py proves nothing")

    source = open(AGENT_PY, encoding="utf-8").read()
    hints = _hints(source)
    assert not hints, "\n".join(
        "solus/agent.py:%d: %r" % (line, text[:90]) for line, text in hints)


def test_the_kept_dispatcher_has_no_caller_in_chat():
    """The exclusion above is only honest while nothing outside it calls it.

    `_command` stays in the file by the plan's own instruction, and its
    strings are the ones the scan skips. The moment a chat path calls it
    again, those strings can reach him, so this pins the callers at zero -
    inside the kept block itself is allowed (`_command` reaches
    `_approval_cmd`, which is the same dead code).
    """
    tree = ast.parse(open(AGENT_PY, encoding="utf-8").read())
    kept = []
    for node in ast.walk(tree):
        if (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name in _KEPT):
            kept.append((node.lineno, node.end_lineno))
    callers = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        if not (isinstance(fn, ast.Attribute) and fn.attr in _KEPT):
            continue
        line = getattr(node, "lineno", 0)
        if not any(a <= line <= b for a, b in kept):
            callers.append((line, fn.attr))
    assert not callers, (
        "these lines still call the command dispatcher from chat: %r"
        % (callers,))
