"""A memory-file scrub that failed is not a scrub that found nothing.

_forget swallowed the exception from memfiles.forget, so the reply could say
"I hold nothing about X in facts, notes, history or summaries" while the memory
files still held it. A wrong claim about what happened to his data is worse than
a missing sentence.
"""
from types import SimpleNamespace

from stick import memfiles, tools
from stick.store import Store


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


def test_the_removed_n_reply_says_a_failed_scrub(tmp_path, monkeypatch):
    """The path where facts really were removed: the sentence rides in the
    "left" list, and nothing else in the tree would notice if it were dropped
    from there."""
    def _boom(*a, **k):
        raise OSError("disk full")
    ctx = _ctx(tmp_path)
    ctx.store.remember("fact", "alpha beta is a topic", status="confirmed",
                       source="tool", trust="owner")
    monkeypatch.setattr(memfiles, "forget", _boom)
    out = tools._forget({"query": "alpha beta"}, ctx, None)
    assert "removed" in out.lower(), out
    assert "could not be scrubbed" in out, out

    monkeypatch.setattr(memfiles, "forget", lambda *a, **k: 0)
    ctx2 = _ctx(tmp_path / "quiet")
    ctx2.store.remember("fact", "alpha beta is a topic", status="confirmed",
                        source="tool", trust="owner")
    out2 = tools._forget({"query": "alpha beta"}, ctx2, None)
    assert "could not be scrubbed" not in out2, out2


def test_the_one_word_final_reply_says_a_failed_scrub(tmp_path, monkeypatch):
    """The last return: one word, nothing matched. Its sentence is the one that
    stops "nothing matched" reading as "and the files are clean too"."""
    def _boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(memfiles, "forget", _boom)
    ctx = _ctx(tmp_path)
    out = tools._forget({"query": "zzznotopic"}, ctx, None)
    assert "nothing matched" in out, out
    assert "could not be scrubbed" in out, out

    monkeypatch.setattr(memfiles, "forget", lambda *a, **k: 0)
    ctx2 = _ctx(tmp_path / "quiet")
    out2 = tools._forget({"query": "zzznotopic"}, ctx2, None)
    assert "could not be scrubbed" not in out2, out2
