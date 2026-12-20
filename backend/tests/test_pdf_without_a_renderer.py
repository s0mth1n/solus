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
    for name in [m for m in sys.modules if m == "fpdf" or m.startswith("fpdf.")]:
        monkeypatch.delitem(sys.modules, name, raising=False)
    monkeypatch.delitem(sys.modules, "solus.docgen", raising=False)
    finder = _NoFpdf()
    monkeypatch.setattr(sys, "meta_path", [finder] + sys.meta_path)
    module = importlib.import_module("solus.docgen")
    yield module
    monkeypatch.delitem(sys.modules, "solus.docgen", raising=False)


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
