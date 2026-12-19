"""A document he sends again is read again (12-19).

THE DEFECT, measured on main 72e472dc: a file sent again with one figure
changed was never re-read, so answers kept quoting the version he replaced,
with a citation that made the stale figure look checked.

    boiler.txt  ... invoice total was 412.50 pounds.   -> indexed, answers 412.50
    boiler.txt  ... invoice total was 512.50 pounds.   -> "Nothing new to index."
    ask again                                          -> 412.50, cited to the file

The cause was one line: `done` is a persisted set of PATHS and nothing
compared a file's mtime or size, so once a path was indexed it was never
looked at again.

The other way he sends a correction - a new file name - indexed both versions
and returned both passages, the old one first and neither labelled.

WHAT IS DONE HERE: a changed file (mtime or size) is read again, and a second
file whose text is the first with a word or two changed marks the older name
as superseded: it is ranked after the new one and says so in its citation.
Nothing is deleted.
"""
import os
import time

import pytest

from solus import docanswer, docindex
from solus.store import Store

OLD = ("Boiler service record. The boiler service is on 3 March. "
       "The invoice total was 412.50 pounds.")
NEW = ("Boiler service record. The boiler service is on 3 March. "
       "The invoice total was 512.50 pounds.")
NEWER = ("Boiler service record. The boiler service is on 3 March. "
         "The invoice total was 612.50 pounds.")


def _store(tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    return Store(str(tmp_path)), inbox


def _write(path, text):
    path.write_text(text, encoding="utf-8")
    # a real edit moves the mtime; some filesystems keep it to the second
    later = time.time() + 2
    os.utime(str(path), (later, later))


def test_a_changed_file_is_read_again(tmp_path):
    st, inbox = _store(tmp_path)
    p = inbox / "boiler.txt"
    p.write_text(OLD, encoding="utf-8")
    try:
        docindex.backfill(st, str(tmp_path))
        assert "412.50" in docanswer.passages(st, "invoice total boiler")[0]["text"]

        _write(p, NEW)
        got = docindex.backfill(st, str(tmp_path))
        assert got["indexed"] == 1, got
        text = docanswer.passages(st, "invoice total boiler")[0]["text"]
        assert "512.50" in text, text
        assert "412.50" not in text, text
    finally:
        st.close()


def test_an_unchanged_file_is_not_read_again(tmp_path):
    st, inbox = _store(tmp_path)
    (inbox / "boiler.txt").write_text(OLD, encoding="utf-8")
    try:
        docindex.backfill(st, str(tmp_path))
        got = docindex.backfill(st, str(tmp_path))
        assert got["indexed"] == 0, got
        assert "nothing new to index" in docindex.backfill_summary(got)
    finally:
        st.close()


def test_a_correction_under_a_new_name_says_which_is_current(tmp_path):
    st, inbox = _store(tmp_path)
    (inbox / "boiler.txt").write_text(OLD, encoding="utf-8")
    try:
        docindex.backfill(st, str(tmp_path))
        (inbox / "boiler-v2.txt").write_text(NEWER, encoding="utf-8")
        docindex.backfill(st, str(tmp_path))
        hits = docanswer.passages(st, "invoice total boiler")
        assert hits, "nothing came back"
        # the correction answers first, and the copy it replaced says so
        assert hits[0]["document"] == "boiler-v2.txt", hits[0]
        older = [h for h in hits if h["document"] == "boiler.txt"]
        assert older and older[0].get("superseded_by") == "boiler-v2.txt", older
        assert "[superseded by boiler-v2.txt]" in docindex.cite(older[0])
        assert "[superseded" not in docindex.cite(hits[0])
    finally:
        st.close()


def test_a_different_document_is_not_marked_superseded(tmp_path):
    """Two documents that merely share a subject are both current."""
    st, inbox = _store(tmp_path)
    (inbox / "boiler.txt").write_text(OLD, encoding="utf-8")
    (inbox / "invoice.txt").write_text(
        "Invoice 4471 for the freight total of 4291 rupees. Payment is due "
        "within thirty days of the invoice date.", encoding="utf-8")
    try:
        docindex.backfill(st, str(tmp_path))
        assert docindex.superseded_map(st) == {}
    finally:
        st.close()


def test_the_stamp_is_what_makes_it_re_read(tmp_path):
    """It bites: record the new file's own stamp as if it had been indexed,
    which is what the old path-only set did, and the change is missed."""
    st, inbox = _store(tmp_path)
    p = inbox / "boiler.txt"
    p.write_text(OLD, encoding="utf-8")
    try:
        docindex.backfill(st, str(tmp_path))
        _write(p, NEW)
        state = docindex._state(st)
        stat = os.stat(str(p))
        state["files"][str(p)] = [float(stat.st_mtime), int(stat.st_size)]
        docindex._save_state(st, state)
        got = docindex.backfill(st, str(tmp_path))
        assert got["indexed"] == 0, got
        assert "412.50" in docanswer.passages(st, "invoice total boiler")[0]["text"]
    finally:
        st.close()


def test_without_the_supersede_step_both_copies_come_back_unlabelled(
        tmp_path, monkeypatch):
    """It bites the other half: with the comparison taken out, the older copy
    comes back with no mark."""
    st, inbox = _store(tmp_path)
    (inbox / "boiler.txt").write_text(OLD, encoding="utf-8")
    try:
        docindex.backfill(st, str(tmp_path))
        monkeypatch.setattr(docindex, "_note_supersede",
                            lambda store, document, superseded: superseded)
        (inbox / "boiler-v2.txt").write_text(NEWER, encoding="utf-8")
        docindex.backfill(st, str(tmp_path))
        hits = docanswer.passages(st, "invoice total boiler")
        assert not any(h.get("superseded_by") for h in hits), hits
    finally:
        st.close()
