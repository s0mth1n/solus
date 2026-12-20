"""One token masks a secret, everywhere.

12-20: secrets.scrub wrote [secret] while redact.py, audit.py, export.py and
the trace sites wrote [redacted]. Two spellings make the product's promise
unverifiable from outside: a check for [redacted] cannot see a value that the
scrub path masked, and a reader cannot tell the product's masking from a
literal the model wrote. The issue is #252.

A mask may name the kind it took out, inside the same token - export.py writes
[redacted credential] - so the rule this file holds is: every mask starts with
[redacted, and no module writes a second spelling of it.
"""
import ast
import os
import re

from solus import audit, export, redact, secrets

HERE = os.path.dirname(os.path.abspath(__file__))
SOLUS = os.path.join(os.path.dirname(HERE), "solus")

#: a mask is [redacted] or [redacted <kind>], and nothing else
MASK = re.compile(r"\[redacted(?: [a-z ]+)?\]")


def _stored(tmp_path, value="hunter2hunter2hunter2"):
    secrets.configure(str(tmp_path))
    secrets.save("GOOGLE_CLIENT_SECRET", value, ["oauth2.googleapis.com"])
    return value


def test_a_stored_secret_is_masked_with_the_one_token(tmp_path):
    value = _stored(tmp_path)
    out = secrets.scrub(f"the key is {value} and that is all")
    assert out == "the key is [redacted] and that is all", out
    assert "[secret]" not in out, out


def test_the_scrub_the_audit_and_the_redactor_agree(tmp_path):
    """Three paths that mask for three different reasons, one token between
    them, so a reader does not have to know which module wrote the line."""
    value = _stored(tmp_path)
    scrubbed = secrets.scrub(value)
    redacted = redact.redact(f"password={value}")
    audited = audit._mask(f"the key is {value}")
    for out in (scrubbed, redacted, audited):
        assert MASK.search(out), out
        assert "[secret]" not in out, out


def test_a_mask_that_names_the_kind_is_the_same_token(tmp_path):
    """export.py says what it took out, which is worth keeping: the kind is a
    suffix inside the one token, not a second spelling of it."""
    out, found = export.redactions("token=abcdefghijklmnop")
    assert found, out
    assert MASK.search(out), out
    assert "[secret]" not in out, out


def _docstrings(tree):
    """The string nodes that are docstrings, which may name the old token
    when they explain why it went."""
    keep = set()
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(body, list) and body:
            first = body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value,
                                                          ast.Constant):
                keep.add(id(first.value))
    return keep


def test_no_module_writes_a_second_mask_token():
    """The guard, and the reason the other three tests exist: a fourth
    spelling added tomorrow reds here instead of shipping. It reads the
    product's own source, so a new masking path is covered without anyone
    remembering to add it to a list.

    Docstrings are exempt on purpose: the module that had the old token
    explains in prose why it went, and that sentence is not a mask.
    """
    second = re.compile(r"\[\s*secret\s*\]")
    bad = []
    for name in sorted(os.listdir(SOLUS)):
        if not name.endswith(".py"):
            continue
        path = os.path.join(SOLUS, name)
        with open(path, encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), filename=name)
        prose = _docstrings(tree)
        for node in ast.walk(tree):
            if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                    and id(node) not in prose
                    and second.fullmatch(node.value.strip())):
                bad.append(f"{name}:{node.lineno}")
    assert not bad, ("a second mask token is written at " + ", ".join(bad)
                     + " - a mask starts with [redacted (see #252)")
