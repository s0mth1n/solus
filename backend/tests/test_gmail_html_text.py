"""The HTML-to-text extractor for a message body.

Ported from gmail_helpers._HTMLBlockTextExtractor (google_workspace_mcp, MIT).
The port kept the extractor's shape and lost one element of its block set:
`center`. A <center> line then glued onto whatever followed it, which is the
same signature-gluing defect the extractor exists to prevent.

The block set is a list, so nothing but a test that names the boundaries keeps
it whole. That is what the last test here is for: it walks the set, so a future
edit that drops an element is red rather than silent.
"""

import pytest

from stick.gmail import html_to_text


@pytest.mark.parametrize("markup,expected", [
    # a signature laid out one line per div: why the extractor exists at all
    ("<div>Erik</div><div>Engineer</div>", "Erik\nEngineer"),
    ("one<br>two", "one\ntwo"),
    ("<p>para</p><p>next</p>", "para\nnext"),
    # the element the port had dropped: upstream lists it, this port did not
    ("<center>a</center>b", "a\nb"),
    ("a<center>b</center>", "a\nb"),
])
def test_a_block_boundary_is_a_line_break(markup, expected):
    assert html_to_text(markup) == expected


def test_inline_markup_does_not_break_a_line():
    assert html_to_text("<p>one <b>bold</b> two</p>") == "one bold two"


def test_table_cells_are_a_space_not_a_line():
    assert html_to_text("<table><tr><td>a</td><td>b</td></tr></table>") == "a b"


def test_script_and_style_are_dropped():
    assert html_to_text(
        "<div>x</div><script>bad()</script><div>y</div>") == "x\ny"


# The elements the port's own block set carries, one case each. Every one of
# them is a line break before and after the text it wraps.
BLOCK_ELEMENTS = [
    "address", "article", "aside", "blockquote", "center", "dd", "div", "dl",
    "dt", "fieldset", "figcaption", "figure", "footer", "form", "h1", "h2",
    "h3", "h4", "h5", "h6", "header", "hr", "li", "main", "nav", "ol", "p",
    "pre", "section", "table", "tbody", "tfoot", "thead", "tr", "ul",
]


@pytest.mark.parametrize("tag", BLOCK_ELEMENTS)
def test_every_block_element_breaks_the_line(tag):
    assert html_to_text(f"<{tag}>a</{tag}>b") == "a\nb"
    assert html_to_text(f"a<{tag}>b</{tag}>") == "a\nb"


def test_the_block_set_still_carries_upstreams_elements():
    """Named one by one so a dropped element is a red, not a quiet glue."""
    from stick.gmail import _BlockText
    upstream = {
        "address", "article", "aside", "blockquote", "center", "dd", "div",
        "dl", "dt", "fieldset", "figcaption", "figure", "footer", "form",
        "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "li", "main",
        "nav", "ol", "p", "pre", "section", "table", "tbody", "tfoot",
        "thead", "tr", "ul",
    }
    assert upstream <= set(_BlockText._BLOCK)
