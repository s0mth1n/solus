"""Two functions that promise never to raise, and did (issue #182).

_append_line is called by record() before every outbound connect, so a value it
cannot serialise broke the request it was recording. memfiles.read promised the
empty answer and raised for a name that is not one of the five.
"""

import json

from stick import egress, memfiles


def test_a_why_that_cannot_be_serialised_does_not_break_the_record(
        tmp_path, monkeypatch):
    egress.configure_log(str(tmp_path))
    # PUT BACK WHAT WE CHANGE (12-19). Assigning the module attribute directly
    # leaks into every file that runs after this one, and
    # tests/test_a_test_does_not_stub_a_module_by_assignment names these lines.
    monkeypatch.setattr(egress, "_LOG_BROKEN", False)
    entry = egress.record("GET", "https://example.com/x", "allowed",
                          why=object())          # json cannot encode this
    assert entry["url"].endswith("/x")             # the record still exists
    assert any(r is entry for r in egress.records())
    lines = (tmp_path / "egress.jsonl").read_text(encoding="utf-8").splitlines()
    assert lines, "the record must still reach the disk"
    got = json.loads(lines[-1])
    assert got["unserialisable"] is True
    assert got["url"].endswith("/x")
    assert "why" not in got


def test_an_ordinary_record_is_written_whole(tmp_path, monkeypatch):
    """The guard must not cost the fields a normal record carries."""
    egress.configure_log(str(tmp_path))
    monkeypatch.setattr(egress, "_LOG_BROKEN", False)
    egress.record("POST", "https://example.com/y", "refused", why="no key")
    got = json.loads((tmp_path / "egress.jsonl").read_text(
        encoding="utf-8").splitlines()[-1])
    assert got["why"] == "no key"
    assert got["verdict"] == "refused"


def test_read_of_an_unknown_name_is_empty_and_does_not_raise(tmp_path):
    assert memfiles.read(str(tmp_path), "bogus") == ""
    assert memfiles.read(str(tmp_path), "") == ""


def test_write_still_refuses_an_unknown_name(tmp_path):
    """The strict check moved to the door that would create a file."""
    try:
        memfiles.write(str(tmp_path), "bogus", "text")
    except memfiles.MemFileError:
        return
    raise AssertionError("write accepted a name that is not one of the five")
