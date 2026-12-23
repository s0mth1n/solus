"""A box without the transliterator boots, and says what it loses.

#316: indic-transliteration publishes one manylinux_2_34_x86_64 wheel and no
sdist, so the phone could not install it at all - and pip stopped the whole
requirements file at that line, which is why the install fix is in
requirements.txt. This holds the other half of the ask: with the library
absent, the app still imports, the Devanagari path degrades to passing the
text through unchanged, and the box says so where he reads it rather than
failing to import or going quiet.

The import half runs in a subprocess with the package blocked on the meta
path, because the point is what a process with no library does, not what this
process can be told to believe. The doctor half drives the real doctor with
translit.AVAILABLE flipped, because a test that needs the library to be
uninstalled is a test nobody can run on a box that has it.
"""
import os
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)

_BLOCKED = '''
import sys

class _NoTranslit:
    """Make indic_transliteration unimportable the way a missing wheel does."""
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] == "indic_transliteration":
            raise ImportError("no indic_transliteration on this box")
        return None

sys.meta_path.insert(0, _NoTranslit())
try:
    import indic_transliteration
except ImportError:
    pass
else:
    raise SystemExit("the blocker did not block")

from stick import translit
assert translit.AVAILABLE is False, "translit still reports the library present"
assert translit.MISSING, "translit knows it is missing but says nothing about why"
assert translit.to_latin("\\u0915\\u0932") == "\\u0915\\u0932", (
    "with no library the text has to come back unchanged, not lost")
# the modules a turn touches: if any of them imported the library at module
# scope, this is the import that fails on the phone
import stick.agent  # noqa: F401
import stick.doctor  # noqa: F401
print("ok")
'''


def test_the_app_imports_and_the_text_passes_through_with_no_transliterator(
        tmp_path):
    script = tmp_path / "no_translit.py"
    script.write_text(_BLOCKED)
    env = dict(os.environ)
    env["PYTHONPATH"] = BACKEND + os.pathsep + env.get("PYTHONPATH", "")
    env.setdefault("STICK_NO_TELEGRAM", "1")
    got = subprocess.run([sys.executable, str(script)], cwd=str(tmp_path),
                         capture_output=True, text=True, timeout=300, env=env)
    assert got.returncode == 0, got.stdout[-2000:] + got.stderr[-3000:]
    assert got.stdout.strip().endswith("ok")


def _check(app, monkeypatch, available):
    from stick import doctor, translit
    monkeypatch.setattr(translit, "AVAILABLE", available)
    monkeypatch.setattr(translit, "MISSING",
                        "" if available else "ModuleNotFoundError: no module")
    got = {c["id"]: c for c in doctor.doctor(app)["checks"]}
    assert "translit" in got, "the doctor has no translit check"
    return got["translit"]


def test_the_doctor_names_the_devanagari_loss_and_how_to_fix_it(
        tmp_path, monkeypatch):
    from test_core import make_app
    app, srv = make_app(tmp_path, [])
    try:
        gone = _check(app, monkeypatch, False)
        assert gone["level"] == "warn", gone
        said = (gone["message"] + " " + gone["fix"]).lower()
        assert "devanagari" in said, gone
        assert "voice note" in said, gone
        assert "indic-transliteration" in said, (
            "the fix has to name the package, or the warn is a mood: %r" % gone)

        there = _check(app, monkeypatch, True)
        assert there["level"] == "ok", there
        assert "devanagari" in there["message"].lower(), there
    finally:
        srv.stop()
