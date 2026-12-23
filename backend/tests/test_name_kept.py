"""His filename is his filename.

12-17: the delivery quietly renamed his file. "report final.pdf" went out as
"report.pdf" and "plan (1).pdf" as "plan.pdf", because the display name
stripped a "copy"/"final"/(n) tail from the stem. Nothing said the name had
changed, so a file that came back under a different name than the one he
sent was the same family as every other claim tonight: a sentence about a
delivery that disagrees with the delivery.

A junk name (a hash, tmp123, output, untitled) still takes the task's title:
that name was never his.
"""
import pytest

from stick.agent import _display_name


@pytest.mark.parametrize("name", [
    "report final.pdf",
    "report final 2.pdf",
    "plan (1).pdf",
    "my report (copy).pdf",
    "notes copy.md",
    "budget - copy.xlsx",
    "quarterly_report_v2.pdf",
    "resume-é✓.pdf",
    "my report.pdf",
])
def test_a_name_he_chose_is_delivered_unchanged(name):
    assert _display_name(name, "Pi digits PDF") == name


def test_a_junk_name_still_takes_the_title():
    assert _display_name("8f3ac2d1.pdf", "Pi digits PDF") == "Pi digits.pdf"
    assert _display_name("output.pdf", "Pi digits PDF") == "Pi digits.pdf"
    assert _display_name("untitled.pdf", "Pi digits PDF") == "Pi digits.pdf"
    # and with no title there is nothing to invent: the name stays
    assert _display_name("output.pdf", "") == "output.pdf"
