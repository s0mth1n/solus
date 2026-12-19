"""Two writes that changed what the product believes and said nothing when
they failed (issue #176, the two in the store).

A memory with no vector is invisible to the semantic lane for good; a summary
log that could not be scrubbed keeps the words a forget was meant to remove.
Both now name the failure - a line in the log, and for the scrub a field in the
report the caller reads back to him.
"""

import json

from solus.store import Store


def _log(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def test_a_memory_whose_vector_failed_says_so(tmp_path):
    st = Store(str(tmp_path))
    st._vec_ready = lambda: True
    st._vec_table = lambda: True
    import solus.embedding as embed

    def boom(*a, **k):
        raise RuntimeError("the embedding lane is down")

    orig = embed.embed
    embed.embed = boom
    try:
        st._vec_add(1, "my flight is at 6pm on sunday")
    finally:
        embed.embed = orig
    lines = _log(str(tmp_path / "log.jsonl"))
    assert any(x.get("event") == "vec_add_failed" for x in lines), lines


def test_a_summary_log_that_could_not_be_scrubbed_says_so(tmp_path):
    st = Store(str(tmp_path))
    st.kv_set("chat_summary_log", "{not json at all")
    rep = st.scrub_derived("my flight is at 6pm on sunday")
    assert "summary_log_error" in rep, rep
    assert "could not be scrubbed" in rep["summary_log_error"]
    lines = _log(str(tmp_path / "log.jsonl"))
    assert any(x.get("event") == "scrub_summary_log_failed" for x in lines)


def test_a_scrub_that_worked_says_nothing_alarming(tmp_path):
    st = Store(str(tmp_path))
    st.kv_set("chat_summary_log", json.dumps(
        [{"text": "he asked about my flight is at 6pm on sunday"}]))
    rep = st.scrub_derived("my flight is at 6pm on sunday")
    assert "summary_log_error" not in rep, rep
