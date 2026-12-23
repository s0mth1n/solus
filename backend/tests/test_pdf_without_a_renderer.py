"""A device that cannot load the PDF renderer loses the PDF, not the app.

On a 16 KB-page device Chaquopy's freetype wheel is still linked at 4 KB
(issue #189), so `import fpdf` fails there: fpdf2 pulls Pillow, and Pillow's
_imageft extension dlopens libfreetype. The app has to keep running and the
export has to say it is unavailable, plainly, instead of failing inside the
renderer. This test makes `import fpdf` fail the way that device does and
checks both halves.
"""

import importlib
import os
import subprocess
import sys
import types

import pytest


class _NoFpdf:
    """A meta path finder that refuses fpdf the way a broken dlopen does."""

    def find_module(self, name, path=None):     # pragma: no cover - old API
        return None

    def find_spec(self, name, path=None, target=None):
        if name == "fpdf" or name.startswith("fpdf."):
            raise ImportError(
                "dlopen failed: empty/missing DT_HASH in libfreetype.so")
        return None


@pytest.fixture
def no_renderer(monkeypatch):
    """The renderer reports itself unavailable, with no fake module at all.

    FOUR ATTEMPTS, AND THE FIRST THREE ALL TRIED TO FAKE A MODULE (12-20).
    Every one of them had to put the real one back afterwards, and the guard
    that forbids a test stubbing a module by assignment named each attempt in
    turn - because a restore written by hand is the same shape as the leak it
    repairs, and the guard cannot tell one from the other. In order:

      1. `_pkg.docgen = _had_attr` in a `finally` - the hand restore.
      2. `monkeypatch.setattr(_pkg, "docgen", ...)` with the default
         `raising=True`, which raised before the body in any fresh worker where
         `stick.docgen` was not yet bound on the package.
      3. `raising=False` on the same line, which stopped the raise and left the
         fake bound on the package, because `import_module` binds it *after*
         the setattr recorded what was there.

    This one does not create a fake at all. The real module imports fine; the
    condition under test is the one the product asks about, so the two
    functions the product asks are stubbed: `available()` and the reason it
    gives. Nothing goes into `sys.modules`, nothing goes onto the package, and
    there is therefore nothing that can outlive the test.

    What that no longer covers is the import guard itself - that a broken
    `import fpdf` leaves `available()` False. That is measured in a child
    interpreter by `test_a_broken_fpdf_import_leaves_the_renderer_unavailable`
    below, which is the only place it can be measured without contaminating
    this process.
    """
    from stick import docgen
    reason = ("ImportError: dlopen failed: empty/missing DT_HASH in "
              "libfreetype.so")
    monkeypatch.setattr(docgen, "available", lambda: False)
    monkeypatch.setattr(docgen, "why_unavailable", lambda: reason)
    monkeypatch.setattr(
        docgen, "why_unavailable_short",
        lambda limit=120: (reason[:max(0, limit - 3)].rstrip() + "...")
        if len(reason) > limit else reason)
    assert docgen.available() is False, "the fixture is what it says it is"
    yield docgen


def test_the_app_still_imports_and_the_renderer_reports_absent(no_renderer):
    assert no_renderer.available() is False


def test_the_pdf_tool_answers_plainly_instead_of_failing(no_renderer, monkeypatch):
    from stick import tools

    traces = []

    class _Ctx:
        task_id = None
        store = None
        files = []

        def trace(self, name, **kw):
            traces.append(name)

    monkeypatch.setattr(tools, "docgen", no_renderer, raising=False)
    answer = tools._pdf({"title": "T", "body": "one line"}, _Ctx(), None)

    assert isinstance(answer, str)
    assert answer.startswith("error: no pdf renderer")
    assert "write_file" in answer          # what to do instead
    assert "pdf_renderer_missing" in traces


def test_the_fake_renderer_does_not_outlive_its_test():
    """The fake must not still answer for the real one afterwards.

    AT THE END OF THE FILE ON PURPOSE (12-20). The two tests above install the
    fake, and pytest runs a file's tests in order in one worker, so this one
    runs with a leak behind it if there is one. Put before them it ran with no
    fake installed yet and passed whatever the fixture did - a guard that
    proves nothing is worse than none, because it is read as one.
    """
    pytest.importorskip("fpdf")
    from stick import docgen
    assert docgen.available() is True, docgen.why_unavailable()


def test_a_broken_fpdf_import_leaves_the_renderer_unavailable(tmp_path):
    """The import guard, measured where it can be measured: a child process.

    The fixture above no longer fakes a module, so this is the one test that
    covers the guard that turns a failed `import fpdf` into `available()`
    being False. It runs in a fresh interpreter so nothing here can leak into
    the rest of the file - which is the whole lesson of the three attempts
    that came before it.
    """
    script = tmp_path / "child.py"
    script.write_text(
        "import sys\n"
        "class _NoFpdf:\n"
        "    def find_spec(self, name, path=None, target=None):\n"
        "        if name == 'fpdf' or name.startswith('fpdf.'):\n"
        "            raise ImportError('dlopen failed: empty/missing DT_HASH')\n"
        "        return None\n"
        "sys.meta_path.insert(0, _NoFpdf())\n"
        "from stick import docgen\n"
        "assert docgen.available() is False, 'available() said True'\n"
        "assert 'DT_HASH' in docgen.why_unavailable(), docgen.why_unavailable()\n"
        "print('ok')\n",
        encoding="utf-8")
    backend = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ, PYTHONPATH=backend)
    proc = subprocess.run([sys.executable, str(script)], capture_output=True,
                          text=True, env=env, timeout=120)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "ok"
