"""The project is called Stick (12-22). No sentence it can say still calls it Stick.

Every string literal in the package is read; one that says "Stick" would reach
him in a reply, a card, a page or a log line he reads. The one place the old
name is meant to stay is the note that explains the old STICK_* settings.
"""
import io
import tokenize
from pathlib import Path

PKG = Path(__file__).resolve().parents[1] / "stick"


def _strings_naming_stick():
    found = []
    for path in sorted(PKG.rglob("*.py")):
        src = path.read_text(encoding="utf-8")
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            kinds = {tokenize.STRING}
            if hasattr(tokenize, "FSTRING_MIDDLE"):
                kinds.add(tokenize.FSTRING_MIDDLE)
            if tok.type in kinds and "Stick" in tok.string:
                found.append(f"{path.relative_to(PKG.parent)}:{tok.start[0]}")
    return found


def test_no_string_calls_it_stick():
    assert _strings_naming_stick() == []


def test_the_check_would_see_a_string_that_did():
    src = 'x = "Hi, I am Stick."\n'
    toks = list(tokenize.generate_tokens(io.StringIO(src).readline))
    assert any(t.type == tokenize.STRING and "Stick" in t.string for t in toks)


def test_the_start_and_help_menu_says_stick_nowhere_wrong():
    from stick import agent
    src = Path(agent.__file__).read_text(encoding="utf-8")
    assert '"/start", "/start", "Start here"' in src
    assert "Stick" not in src
