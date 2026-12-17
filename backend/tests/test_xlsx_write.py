"""A spreadsheet file the box can write with nothing connected (main 12-17).

The Google Sheet tools need an account, a connection and a granted permission;
a file needs none of the three. Row 67 of docs/COMPARISON.md credits Agent
Zero's Office/ODS work for the capability, and this is the port: xlsx rather
than ODS because a phone opens xlsx by default.

Every case reads the file back through docread.extract_text, which predates the
writer and was not written to agree with it. That is deliberate: a reader
written beside a writer only proves the two agree with each other.
"""
import os

import pytest

from solus import docread, sheetwrite


def _read(path):
    return docread.extract_text(str(path))


def test_the_rows_come_back_through_the_reader_that_predates_the_writer(tmp_path):
    path = tmp_path / "plan.xlsx"
    rows = [["item", "qty", "done"],
            ["milk", 2, True],
            ["bread", 1.5, False],
            ["<&>", "yes", ""]]
    got = sheetwrite.write_xlsx(str(path), rows)
    assert got["ok"], got
    assert os.path.getsize(path) > 0
    assert got["rows"] == 4 and got["columns"] == 3, got

    text = _read(path)
    # the reader puts its own note first, so the sheet header is found,
    # not assumed to be the first line
    assert "[Sheet1]" in text, text
    assert "item\tqty\tdone" in text, text
    # a number is a number: written as a value, not as a string that happens to
    # look like one, and a bool comes back as 1/0 the way a spreadsheet holds it
    assert "milk\t2\t1" in text, text
    assert "bread\t1.5\t0" in text, text
    # the characters that break a naive XML writer
    assert "<&>\tyes" in text, text


def test_a_cell_with_a_newline_survives_the_round_trip(tmp_path):
    """A naive writer produces a file that opens and reads wrong here: the
    newline is legal in XML and legal in a cell, so nothing errors, and the
    text comes back as two cells or as nothing."""
    path = tmp_path / "notes.xlsx"
    got = sheetwrite.write_xlsx(
        str(path), [["note"], ["line one\nline two"], ["after"]])
    assert got["ok"], got
    text = _read(path)
    assert "line one\nline two" in text, text
    assert "after" in text, text


def test_the_sheet_name_is_the_one_that_was_asked_for(tmp_path):
    path = tmp_path / "budget.xlsx"
    assert sheetwrite.write_xlsx(str(path), [["a"]], sheet="Budget")["ok"]
    assert "[Budget]" in _read(path)


def test_nothing_to_write_is_refused_and_leaves_no_file(tmp_path):
    path = tmp_path / "empty.xlsx"
    got = sheetwrite.write_xlsx(str(path), [])
    assert got["ok"] is False and "no rows" in got["error"], got
    assert not path.exists()


def test_a_row_wider_than_the_cap_is_refused_rather_than_truncated(tmp_path):
    path = tmp_path / "wide.xlsx"
    got = sheetwrite.write_xlsx(str(path), [["x"] * (sheetwrite.MAX_COLS + 1)])
    assert got["ok"] is False and "columns" in got["error"], got
    assert not path.exists()


def test_the_column_letters_are_excels_own():
    assert [sheetwrite.column_name(i) for i in (0, 25, 26, 27, 701)] == [
        "A", "Z", "AA", "AB", "ZZ"]
