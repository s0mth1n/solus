"""A memory-file scrub that failed is not a scrub that found nothing.

_forget swallowed the exception from memfiles.forget, so the reply could say
"I hold nothing about X in facts, notes, history or summaries" while the memory
files still held it. A wrong claim about what happened to his data is worse than
a missing sentence.
"""
from types import SimpleNamespace

from solus import memfiles, tools
from solus.store import Store


def _ctx(tmp_path):
    return SimpleNamespace(store=Store(str(tmp_path)),
                           cfg=SimpleNamespace(data_dir=str(tmp_path)),
                           trace=lambda *a, **k: None,
                           is_worker=False, task_id="")


def test_a_failed_file_scrub_is_said(tmp_path, monkeypatch):
    def _boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(memfiles, "forget", _boom)
    ctx = _ctx(tmp_path)
    out = tools._forget({"query": "alpha beta"}, ctx, None)
    assert "could not be scrubbed" in out, out
    assert "disk full" in out, out


def test_a_working_scrub_says_nothing_about_it(tmp_path, monkeypatch):
    monkeypatch.setattr(memfiles, "forget", lambda *a, **k: 0)
    ctx = _ctx(tmp_path)
    out = tools._forget({"query": "alpha beta"}, ctx, None)
    assert "could not be scrubbed" not in out, out
