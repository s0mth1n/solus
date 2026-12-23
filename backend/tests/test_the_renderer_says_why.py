"""A missing PDF renderer says why, not only that (#252 follow-up).

`docgen` imported fpdf inside a bare `except Exception` that set
`_HAVE = False` and threw the exception away. Every caller then said "no PDF
renderer on this box", so seven CI tests went red with the reason gone - a
half-installed package, a broken new release and an absent one all read the
same. The import failure is kept now and travels with the sentence.
"""
import builtins
import importlib

import stick.docgen as docgen


def test_a_broken_import_is_remembered_and_said(monkeypatch):
    real_import = builtins.__import__

    def failing(name, *args, **kwargs):
        if name == "fpdf" or name.startswith("fpdf."):
            raise ImportError("No module named 'fpdf'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", failing)
    reloaded = importlib.reload(docgen)
    try:
        assert reloaded.available() is False
        assert "No module named 'fpdf'" in reloaded.why_unavailable(), \
            reloaded.why_unavailable()
        assert reloaded.why_unavailable().startswith("ImportError:")
    finally:
        monkeypatch.undo()
        importlib.reload(docgen)


def test_a_working_renderer_has_no_reason_to_give():
    importlib.reload(docgen)
    if not docgen.available():
        import pytest
        pytest.skip("this box has no renderer, so there is nothing to assert")
    assert docgen.why_unavailable() == ""


def test_the_sentence_gets_one_capped_line_and_the_log_gets_it_all(monkeypatch):
    """A chat bubble is not a log: the reason he reads is the first line,
    capped, and the whole text stays available for the trace."""
    import builtins
    import importlib

    real_import = builtins.__import__

    def failing(name, *args, **kwargs):
        if name == "fpdf" or name.startswith("fpdf."):
            raise ImportError(
                "No module named 'fpdf'\n  File \"x\", line 1\n"
                + "y" * 400)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", failing)
    reloaded = importlib.reload(docgen)
    try:
        short = reloaded.why_unavailable_short()
        # the first line is short here, so it comes through whole
        assert short == "ImportError: No module named 'fpdf'", short
        assert "\n" not in short
        # the full text, stack and all, is still there for the log
        assert "y" * 400 in reloaded.why_unavailable()
    finally:
        monkeypatch.undo()
        importlib.reload(docgen)


def test_a_long_first_line_is_capped(monkeypatch):
    import builtins
    import importlib

    real_import = builtins.__import__

    def failing(name, *args, **kwargs):
        if name == "fpdf" or name.startswith("fpdf."):
            raise ImportError("ImportError: " + "y" * 400)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", failing)
    reloaded = importlib.reload(docgen)
    try:
        short = reloaded.why_unavailable_short()
        assert len(short) <= 120, len(short)
        assert short.endswith("..."), short
        assert "y" * 400 in reloaded.why_unavailable()
    finally:
        monkeypatch.undo()
        importlib.reload(docgen)
