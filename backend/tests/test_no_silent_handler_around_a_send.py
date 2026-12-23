"""No silent handler around a send, checked mechanically.

Thirty-five handlers used to swallow a failed send with `pass`: a notice, a
warning or a refusal went nowhere and left no record, so the product went
quiet and nothing downstream could tell that it had decided not to tell him.
They trace line_unsaid now.

A one-off transform rots. This walks the AST and fails if any handler that
catches Exception (or nothing) has an empty body, a pass or a continue, while
its try block contains a send. It is the check that would have caught the
transform's own first pass, which was uniform and wrong at eleven sites.
"""
import ast
import glob

#: what a send looks like, by the name it is called with
SEND = {
    "_say", "send", "send_proactive", "emit", "_emit_app", "send_document",
    "send_voice", "send_photo", "send_album", "react", "_store_line",
    "_say_everywhere", "_milestone", "_ack_task", "_speak_reply", "send_to",
    "_deliver",
}


def _called_names(node) -> set:
    names = set()
    for x in ast.walk(node):
        if isinstance(x, ast.Call):
            fn = x.func
            if isinstance(fn, ast.Attribute):
                names.add(fn.attr)
            elif isinstance(fn, ast.Name):
                names.add(fn.id)
    return names


def _silent(handler) -> bool:
    body = [x for x in handler.body
            if not (isinstance(x, ast.Expr) and isinstance(x.value, ast.Constant))]
    if not body:
        return True
    return len(body) == 1 and isinstance(body[0], (ast.Pass, ast.Continue))


def test_no_handler_swallows_a_failed_send():
    bad = []
    for path in sorted(glob.glob("stick/*.py")):
        with open(path, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        for node in ast.walk(tree):
            if not isinstance(node, ast.Try):
                continue
            if not (_called_names(ast.Module(body=node.body, type_ignores=[]))
                    & SEND):
                continue
            for h in node.handlers:
                catches_all = h.type is None or (
                    isinstance(h.type, ast.Name)
                    and h.type.id in ("Exception", "BaseException"))
                if catches_all and _silent(h):
                    bad.append(f"{path}:{h.lineno}")
    assert not bad, (
        "a handler around a send drops the line without a trace; add "
        "self.trace('line_unsaid', ...) to the handler: " + ", ".join(bad))
