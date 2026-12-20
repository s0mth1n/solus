"""A device that cannot load the PDF renderer loses the PDF, not the app.

On a 16 KB-page device Chaquopy's freetype wheel is still linked at 4 KB
(issue #189), so `import fpdf` fails there: fpdf2 pulls Pillow, and Pillow's
_imageft extension dlopens libfreetype. The app has to keep running and the
export has to say it is unavailable, plainly, instead of failing inside the
renderer. This test makes `import fpdf` fail the way that device does and
checks both halves.
"""

import importlib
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
    """A broken renderer for the length of one test, and no longer.

    THE PACKAGE ATTRIBUTE IS THE SECOND DOOR (12-20). `import_module` binds the
    module onto its package as `solus.docgen`, and `from . import docgen` -
    what photo_pdf and tools actually use - reads that binding, not the
    sys.modules entry. This fixture used to delete only the sys.modules entry,
    so the broken module stayed reachable through the package and every PDF
    test that ran after it in the same worker failed with this fixture's own
    fake ImportError: "no PDF renderer ... dlopen failed: empty/missing
    DT_HASH in libfreetype.so". On CI that reads as a runner with no freetype;
    the runner has one (its own startup line says pdf_renderer available
    true), and the message was ours. Both doors are put back below.
    """
    import solus as _pkg
    _had_attr = getattr(_pkg, "docgen", None)
    _had_mod = sys.modules.get("solus.docgen")
    for name in [m for m in sys.modules if m == "fpdf" or m.startswith("fpdf.")]:
        monkeypatch.delitem(sys.modules, name, raising=False)
    sys.modules.pop("solus.docgen", None)
    finder = _NoFpdf()
    monkeypatch.setattr(sys, "meta_path", [finder] + sys.meta_path)
    module = importlib.import_module("solus.docgen")
    assert module.available() is False, "the fixture is what it says it is"
    try:
        yield module
    finally:
        if _had_mod is not None:
            sys.modules["solus.docgen"] = _had_mod
        else:
            sys.modules.pop("solus.docgen", None)
        if _had_attr is None:
            try:
                delattr(_pkg, "docgen")
            except AttributeError:
                pass
        else:
            _pkg.docgen = _had_attr


def test_the_app_still_imports_and_the_renderer_reports_absent(no_renderer):
    assert no_renderer.available() is False


def test_the_pdf_tool_answers_plainly_instead_of_failing(no_renderer, monkeypatch):
    from solus import tools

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
    from solus import docgen
    assert docgen.available() is True, docgen.why_unavailable()
