"""Two document-rendering defects, both tested at the page.

REG-132: a prose document whose body carries a markdown table is rendered by
the prose path as a real table - seven columns, laid out as a table - while
doc_rows and doc_sources stay empty. On the page it is indistinguishable from
a table document whose rows were actually checked, so the reader trusts a
shape nothing stands behind. A prose document shows its words as words, and a
table appears only in a table document.

REG-125: "Every figure below is one the table states." is emitted by the
read-back that drops unbacked figures and printed at the foot of the
document. Its trigger is a dropped figure, which is the one case where it is
false: the sentence says every figure is stated exactly when some were taken
out.
"""

import subprocess

from solus import tools
from solus.store import Store
from test_core import make_cfg, run


STATED = "Every figure below is one the table states."

# a prose body with a markdown table in it, the shape the live run produced
PROSE_WITH_TABLE = """## Morning departures from Pune

Two carriers fly the route before nine in the morning.

| Airline | Flight | Departs | Arrives | Duration | Base fare | Discounted fare |
| --- | --- | --- | --- | --- | --- | --- |
| IndiGo | 6E 2375 | 07:25 | 09:35 | 2h 10m | 8,146 | 7,312 |
| Akasa Air | QP1802 | 08:50 | 11:15 | 2h 25m | 9,454 | 8,902 |
"""

# a prose body with no table at all, and one sentence quoting a figure the
# rows above it do not carry (the live run's other shape)
PROSE_NO_TABLE = """## Morning departures from Pune

Two carriers fly the route before nine in the morning.

6E 2375 07:25 09:35 2h 10m 8,146
QP1802 08:50 11:15 2h 25m 9,454

The cheapest seat of the morning is 6,619 on the same flight.
"""


def _ctx(tmp_path):
    ctx = tools.ToolContext(make_cfg(tmp_path, []), Store(str(tmp_path)))
    ctx.task_id = ctx.store.task_create("Morning departures from Pune",
                                        "departures as a pdf")
    return ctx


def _build(ctx, kind, body, filename):
    return run(tools.run_tool("pdf", {"title": "Morning departures from Pune",
                                      "filename": filename, "kind": kind,
                                      "body": body}, ctx))


def _page(path):
    return subprocess.run(["pdftotext", path, "-"], capture_output=True,
                          text=True).stdout


def test_a_prose_document_shows_its_table_as_words_not_as_a_table(tmp_path):
    """The prose path renders a markdown table in the body as a table.

    A table document is a document whose rows were sent as data, accepted
    against the page each one came from, and held: doc_rows says what it
    carries. A prose document carries no rows, so a table on its page is a
    shape claiming a check that never ran. Two answers are honest - the
    table stays the worker's words, or the call is refused and says why - and
    a third, a laid-out table over an empty row store, is the defect.
    """
    ctx = _ctx(tmp_path)
    out = _build(ctx, "prose", PROSE_WITH_TABLE, "morning-departures")
    if out.startswith("error"):
        # refusing is honest only if the refusal names what it refused
        assert "table" in out.lower(), out
        assert not [f for f in ctx.files if f.endswith(".pdf")], ctx.files
        return
    txt = _page(ctx.files[-1])
    assert "|" in txt, (
        "the prose document was built as a table: the markdown table in the "
        "body came out as laid-out columns, and the row store behind it is "
        + repr(ctx.store.kv_get("doc_rows:" + str(ctx.task_id)))
        + " with sources " + repr(ctx.store.kv_get("doc_sources:"
                                                   + str(ctx.task_id)))
        + ", so the page reads as a table whose rows were checked. A prose "
          "document shows its words as words.\n\n" + txt)
    # the body's words survive, they are just not dressed as a table
    assert "IndiGo" in txt and "8,146" in txt, txt


def test_the_stated_figures_sentence_never_ships_over_a_dropped_figure(tmp_path):
    """The sentence that says every figure is stated is emitted by the drop.

    On the page: a prose document with no table, one sentence quoting a
    figure its rows do not carry, so the read-back drops that sentence and
    the note it returns is printed at the foot. The note must not tell the
    reader every figure is stated when the reason it exists is that one was
    taken out, and a prose document must not carry the sentence at all.
    """
    ctx = _ctx(tmp_path)
    out = _build(ctx, "prose", PROSE_NO_TABLE, "morning-departures")
    assert not out.startswith("error"), out
    txt = _page(ctx.files[-1])
    assert "6,619" not in txt, txt          # the unbacked sentence is gone
    assert STATED not in txt, (
        "a figure was dropped and the document still tells the reader every "
        "figure is stated, at the foot of a prose document with no table at "
        "all:\n\n" + txt)
    # and it cannot come back on a table document either: the note is the
    # read-back's own words about a drop, and a drop is exactly when the
    # sentence is false
    from solus.agent import _read_back
    rows = ("| Airline | Flight | Departs | Arrives | Duration | Fare |\n"
            "| --- | --- | --- | --- | --- | --- |\n"
            "| IndiGo | 6E 2375 | 07:25 | 09:35 | 2h 10m | 8,146 |")
    kept, note, fatal = _read_back(
        rows + "\nThe cheapest seat of the morning is 6,619 on the same "
               "flight.", ["9:00"])
    assert not fatal and "6,619" not in kept, (kept, note, fatal)
    assert "every figure" not in note.lower(), (
        "the note returned after dropping a figure claims every figure is "
        "stated: " + repr(note))


def test_a_prose_table_loses_its_separator_row_and_keeps_every_word(tmp_path):
    """REG-132 follow-up: a line of dashes carries nothing to a reader who is
    seeing the pipes, so it goes; every other line stays byte for byte."""
    ctx = _ctx(tmp_path)
    out = _build(ctx, "prose", PROSE_WITH_TABLE, "morning-departures")
    assert not out.startswith("error"), out
    txt = _page(ctx.files[-1])
    assert "---" not in txt, txt
    for word in ("Airline", "Flight", "Discounted fare", "IndiGo", "6E 2375",
                 "QP1802", "8,146", "8,902"):
        assert word in txt, (word, txt)


def test_a_prose_body_with_a_table_is_told_its_values_were_not_checked(tmp_path):
    """The renderer is the net, not the fix. A worker that puts a table in a
    prose body asked for something it did not get, and nothing told it: the
    document still builds, because his words still go out, and the tool
    result says the values were not checked and where the check lives."""
    ctx = _ctx(tmp_path)
    out = _build(ctx, "prose", PROSE_WITH_TABLE, "morning-departures")
    assert not out.startswith("error"), out
    assert "not checked against any page" in out, out
    assert "kind=table" in out, out
    assert [f for f in ctx.files if f.endswith(".pdf")], ctx.files
    # a prose document with no table gets no such sentence
    ctx2 = _ctx(tmp_path)
    out2 = _build(ctx2, "prose", PROSE_NO_TABLE, "morning-departures")
    assert "not checked against any page" not in out2, out2
