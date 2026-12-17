"""A deck the box can write with nothing connected, ported from a peer.

The writer is Agent Zero's plugins/_office/helpers/pptx_writer.py, standard
library only, kept under their names so it can be diffed against theirs. Every
case reads the file back through docread.extract_text's .pptx branch, which
predates the writer and was not written to agree with it.
"""
from solus import docread, slidewrite


def _read(path):
    return docread.extract_text(str(path))


def test_a_deck_comes_back_through_the_reader_that_predates_the_writer(tmp_path):
    path = tmp_path / "deck.pptx"
    got = slidewrite.write_pptx(
        str(path), "Q3 plan",
        "Q3 plan\n---\nRevenue\n- up 12%\n- churn flat\n---\nRisks\n- hiring")
    assert got["ok"], got
    assert got["slides"] == 3, got
    text = _read(path)
    # the titles and the bullets, in the order they were written, with the
    # markdown markers stripped the way the peer strips them
    assert "Q3 plan" in text and "Revenue" in text and "Risks" in text, text
    assert "up 12%" in text and "churn flat" in text and "hiring" in text, text
    assert text.index("Revenue") < text.index("Risks"), text


def test_a_single_block_takes_the_deck_title_and_keeps_its_own_line(tmp_path):
    """Their slides_from_text: one block with no --- and a different first line
    becomes the deck title plus that line as the first bullet."""
    path = tmp_path / "one.pptx"
    assert slidewrite.write_pptx(str(path), "Board update",
                                 "Numbers\n- up 12%")["ok"]
    text = _read(path)
    assert "Board update" in text, text
    assert "Numbers" in text and "up 12%" in text, text


def test_the_characters_that_break_a_naive_writer_survive(tmp_path):
    path = tmp_path / "esc.pptx"
    assert slidewrite.write_pptx(str(path), "<Q3 & Q4>",
                                 "<Q3 & Q4>\n- a < b & c > d")["ok"]
    text = _read(path)
    assert "<Q3 & Q4>" in text, text
    assert "a < b & c > d" in text, text


def test_an_empty_body_still_writes_a_deck_with_its_title(tmp_path):
    path = tmp_path / "empty.pptx"
    got = slidewrite.write_pptx(str(path), "Presentation", "")
    assert got["ok"] and got["slides"] == 1, got
    assert "Presentation" in _read(path)


def test_more_slides_than_the_cap_is_refused_and_leaves_no_file(tmp_path):
    path = tmp_path / "huge.pptx"
    body = "\n---\n".join(f"Slide {i}\n- x" for i in
                          range(slidewrite.MAX_SLIDES + 1))
    got = slidewrite.write_pptx(str(path), "Huge", body)
    assert got["ok"] is False and "slides" in got["error"], got
    assert not path.exists()


def test_the_peer_names_are_kept_so_the_file_can_be_diffed():
    """A port that renames everything cannot be compared with what it came
    from, and the next reader has to work out which writer is which."""
    for name in ("pptx_from_text", "slides_from_text", "normalize_slides",
                 "_clean_slide_line", "_pptx_slide_xml", "_zip_map"):
        assert hasattr(slidewrite, name), name
