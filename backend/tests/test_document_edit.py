"""Editing a file he already has, and the failure that must not destroy it.

main 12-17: an edit reads the saved bytes and writes the whole file back, so a
failure halfway is his deck destroyed rather than his deck unchanged. The first
case here is therefore the failure, before anything is allowed to work.

The shape is Agent Zero's (plugins/_office/helpers/artifact_editor.py): one
entry point dispatching on extension, ops named the way they name them.
"""
import os
import shutil
import subprocess
import zipfile

import pytest

from solus import checkpoints, docedit, docread, slidewrite

BODY = "Q3 plan\n---\nRevenue\n- up 12%"


def _deck(tmp_path, name="deck.pptx", body=BODY):
    path = tmp_path / name
    assert slidewrite.write_pptx(str(path), "Q3 plan", body)["ok"]
    return path


def test_a_failed_write_leaves_the_file_byte_identical(tmp_path, monkeypatch):
    """THE FIRST TEST, because everything else depends on it. os.replace is the
    only moment the file changes, so making it fail is the failure that would
    destroy the deck if the write were done in place."""
    path = _deck(tmp_path)
    before = path.read_bytes()

    def boom(*a, **k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(docedit.os, "replace", boom)
    got = docedit.edit_document(str(path), "append_slide", "Risks\n- hiring")

    assert got["ok"] is False, got
    assert "not made" in got["error"] and "unchanged" in got["error"], got
    assert path.read_bytes() == before          # the deck is the deck
    assert not (tmp_path / "deck.pptx.editing").exists()


def test_a_refused_edit_changes_nothing(tmp_path):
    path = _deck(tmp_path)
    before = path.read_bytes()
    got = docedit.edit_document(str(path), "append_slide", "   ")
    assert got["ok"] is False and "needs something" in got["error"], got
    assert path.read_bytes() == before


def test_an_operation_it_cannot_do_is_refused_by_name(tmp_path):
    path = _deck(tmp_path)
    got = docedit.edit_document(str(path), "delete_text", "x")
    assert got["ok"] is False, got
    assert "delete_text" in got["error"] and "append_slide" in got["error"], got


THEIR_DECK = (
    '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/'
    'main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
    "<a:t>Their title</a:t><a:t>their bullet</a:t></p:sld>")


def _their_deck(tmp_path, name="theirs.pptx"):
    path = tmp_path / name
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("ppt/slides/slide1.xml", THEIR_DECK)
    return path


def test_a_deck_written_elsewhere_is_rebuilt_and_says_so(tmp_path):
    """A DECK WE DID NOT WRITE IS REBUILT, NOT REFUSED (main 12-17). We can
    read its slides, so "add a slide to the deck I sent you" gets a deck with
    his slides plus the new one - and the answer says the formatting is ours,
    because rebuilding his file into something that is not his file silently
    would be worse than refusing. This case replaced one that asserted the
    refusal, which was the old shape."""
    path = _their_deck(tmp_path)
    got = docedit.edit_document(str(path), "append_slide",
                                "Risks\n- hiring")
    assert got["ok"] is True, got
    assert got["rebuilt"] is True, got
    text = docread.extract_text(str(path))
    # his slide survived, in its words, and the new one is on the end
    assert "Their title" in text and "their bullet" in text, text
    assert text.index("their bullet") < text.index("Risks"), text
    assert "hiring" in text, text


def test_our_own_deck_is_not_reported_as_rebuilt(tmp_path):
    path = _deck(tmp_path)
    got = docedit.edit_document(str(path), "append_slide", "Risks")
    assert got["ok"] is True and got["rebuilt"] is False, got


def test_a_deck_with_no_readable_slides_is_refused(tmp_path):
    path = tmp_path / "empty.pptx"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("ppt/slides/slide1.xml", "<p:sld/>")
    got = docedit.edit_document(str(path), "append_slide", "Risks")
    assert got["ok"] is False and "no slides" in got["error"], got


def test_a_slide_is_appended_and_read_back(tmp_path):
    path = _deck(tmp_path)
    got = docedit.edit_document(str(path), "append_slide",
                                "Risks\n- hiring\n- budget")
    assert got["ok"] is True, got
    text = docread.extract_text(str(path))
    # the two slides that were there are still there, in order
    assert "Q3 plan" in text and "Revenue" in text and "up 12%" in text, text
    assert text.index("Revenue") < text.index("Risks"), text
    assert "hiring" in text and "budget" in text, text


def test_the_bytes_that_were_replaced_are_kept_and_can_be_put_back(tmp_path):
    """The edit is undoable, through the write ledger row 76 landed rather than
    a second mechanism beside it."""
    data = tmp_path / "data"
    (data / "out").mkdir(parents=True)
    # the deck lives inside the data dir, which is where his files are: a path
    # that escapes it is refused by the put-back's own guard, correctly
    path = _deck(data / "out")
    original = path.read_bytes()
    rel = os.path.relpath(path, data)

    assert docedit.edit_document(str(path), "append_slide",
                                 "Risks\n- hiring",
                                 data_dir=str(data))["ok"] is True
    assert path.read_bytes() != original
    rows = checkpoints.versions(str(data), rel)
    assert rows, "nothing was kept before the edit"
    assert checkpoints.undo(str(data), rows[-1]["ref"], rel)["ok"] is True
    assert path.read_bytes() == original


def _soffice():
    for name in ("soffice", "libreoffice"):
        got = shutil.which(name)
        if got:
            return got
    return ""


@pytest.mark.skipif(not _soffice(), reason="no LibreOffice on this box")
def test_the_edited_deck_opens_in_a_real_consumer(tmp_path):
    from pypdf import PdfReader
    path = _deck(tmp_path)
    assert docedit.edit_document(str(path), "append_slide",
                                 "Risks\n- hiring")["ok"] is True
    out = tmp_path / "out"
    out.mkdir()
    r = subprocess.run([_soffice(), "--headless", "--convert-to", "pdf",
                        "--outdir", str(out), str(path)],
                       capture_output=True, text=True, timeout=180)
    assert r.returncode == 0, r.stdout + r.stderr
    assert len(PdfReader(str(out / "deck.pdf")).pages) == 3


def test_both_tools_are_registered_and_kept_off_a_read_only_ask():
    from solus import tools
    assert "slides" in tools._IMPLS and "edit_document" in tools._IMPLS
    assert "edit_document" in tools.READ_ONLY_OFF
    assert "slides" in tools.READ_ONLY_OFF


def test_a_rebuild_says_what_it_could_not_carry(tmp_path):
    """A rebuild carries the text and drops the rest. He is told before he
    opens it, not after: charts, images and notes are named."""
    path = _their_deck(tmp_path)
    got = docedit.edit_document(str(path), "append_slide", "Risks")
    assert got["ok"] is True and got["rebuilt"] is True, got
    note = got.get("note") or ""
    assert "not" in note and "text" in note, note
    for word in ("charts", "images", "notes"):
        assert word in note, note
