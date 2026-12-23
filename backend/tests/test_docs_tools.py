"""Docs: the words of a document, and the document's own shape.

The document below is a small but complete Docs API body: a title, a heading,
a bold run, a link, a bullet, an ordered list, a checklist, a nested item, a
table, a footnote and a person chip. Nothing here touches the network.
"""

import asyncio
from types import SimpleNamespace

import pytest

from stick import gauth, gdocs, netpolicy, secrets
from stick.store import Store
from stick.tools import ToolContext


def run(c):
    return asyncio.run(c)


def _run(text, style=None, link=None):
    ts = dict(style or {})
    if link:
        ts["link"] = link
    return {"textRun": {"content": text, "textStyle": ts}}


def _para(*elements, style="NORMAL_TEXT", bullet=None):
    para = {"elements": list(elements),
            "paragraphStyle": {"namedStyleType": style}}
    if bullet:
        para["bullet"] = bullet
    return {"paragraph": para}


def _cell(text):
    return {"content": [_para(_run(text))]}


DOC = {
    "documentId": "DOC1",
    "title": "Trip plan",
    "body": {"content": [
        {"sectionBreak": {}, "startIndex": 0, "endIndex": 1},
        _para(_run("Trip plan\n"), style="TITLE"),
        _para(_run("Day one\n"), style="HEADING_2"),
        _para(_run("Pack ", {"bold": True}), _run("the list", link={"url": "https://x.test/l"}),
              _run(" before 9.\n")),
        _para(_run("passport\n"), bullet={"listId": "l1", "nestingLevel": 0}),
        _para(_run("visa\n"), bullet={"listId": "l1", "nestingLevel": 1}),
        _para(_run("first thing\n"), bullet={"listId": "l2", "nestingLevel": 0}),
        _para(_run("second thing\n"), bullet={"listId": "l2",
                                              "nestingLevel": 0}),
        _para(_run("book hotel\n", style={"strikethrough": True}),
              bullet={"listId": "l3", "nestingLevel": 0}),
        _para(_run("print tickets\n"),
              bullet={"listId": "l3", "nestingLevel": 0}),
        {"table": {"tableRows": [
            {"tableCells": [_cell("when"), _cell("what")]},
            {"tableCells": [_cell("day one"), _cell("train")]},
        ]}},
        _para(_run("See note"), {"footnoteReference": {"footnoteId": "f1"}},
              _run(".\n")),
        _para({"person": {"personProperties": {"name": "Ana",
                                               "email": "ana@x.test"}}}),
    ]},
    "lists": {
        "l1": {"listProperties": {"nestingLevels": [{"glyphSymbol": "\u25cf"},
                                                    {"glyphSymbol": "\u25cb"}]}},
        "l2": {"listProperties": {"nestingLevels": [{"glyphType": "DECIMAL"}]}},
        "l3": {"listProperties": {"nestingLevels": [
            {"glyphType": "GLYPH_TYPE_UNSPECIFIED"}]}},
    },
    "footnotes": {"f1": {"content": [_para(_run("the note text\n"))]}},
}


@pytest.fixture(autouse=True)
def _clean(tmp_path):
    secrets.configure(str(tmp_path))
    for name in gauth.NAMES:
        secrets.save(name, "fixture-not-a-real-credential",
                     ["oauth2.googleapis.com"])
    gauth.reset()
    netpolicy.configure(None, None)
    yield
    gauth.reset()


@pytest.fixture
def ctx(tmp_path):
    return ToolContext(SimpleNamespace(data_dir=str(tmp_path),
                                       timezone="Asia/Calcutta"),
                       Store(str(tmp_path)))


@pytest.fixture
def gcall(monkeypatch):
    calls = []
    answer = {"doc": DOC}

    async def fake(method, url, params=None, json=None, headers=None,
                   expect=(200, 201, 204)):
        calls.append({"method": method, "url": url, "params": params or {}})
        return answer["doc"]

    monkeypatch.setattr(gauth, "call", fake)
    return SimpleNamespace(calls=calls, answer=answer)


# ---------- the shape ----------

def test_structure_keeps_headings_lists_and_tables(ctx, gcall):
    out = run(gdocs.docs_structure({"document_id": "DOC1"}, ctx))
    assert "# Trip plan" in out
    assert "## Day one" in out
    assert "**Pack**" in out
    assert "[the list](https://x.test/l)" in out
    assert "- passport" in out
    assert "  - visa" in out                 # nested under its parent's column
    assert "1. first thing" in out
    assert "2. second thing" in out          # the counter runs on
    assert "- [x] book hotel" in out         # struck through: checked
    assert "- [ ] print tickets" in out
    assert "| when | what |" in out
    assert "| --- | --- |" in out
    assert "| day one | train |" in out
    assert "[^f1]" in out and "[^f1]: the note text" in out
    assert "[Ana](mailto:ana@x.test)" in out


def test_structure_is_wrapped_as_untrusted_external_content(ctx, gcall):
    out = run(gdocs.docs_structure({"document_id": "DOC1"}, ctx))
    assert out.startswith("<untrusted")
    assert out.rstrip().endswith("</untrusted>")
    assert "read as its structure" in out


# ---------- the words ----------

def test_text_read_keeps_links_tables_and_footnotes(ctx, gcall):
    out = run(gdocs.docs_read({"document_id": "DOC1"}, ctx))
    assert "Trip plan" in out and "Day one" in out
    assert "the list (https://x.test/l)" in out
    assert "passport" in out
    assert "when\twhat" in out               # a table keeps its cells apart
    assert "Footnote f1: the note text" in out
    assert "Ana <ana@x.test>" in out
    assert out.startswith("<untrusted")


def test_the_fetch_asks_for_every_tab(ctx, gcall):
    run(gdocs.docs_read({"document_id": "DOC1"}, ctx))
    assert gcall.calls[0]["params"]["includeTabsContent"] == "true"
    assert gcall.calls[0]["url"].endswith("/documents/DOC1")


def test_a_multi_tab_document_labels_each_tab(ctx, gcall):
    gcall.answer["doc"] = {"title": "Two tabs", "tabs": [
        {"tabProperties": {"title": "Main", "tabId": "t.1"},
         "documentTab": {"body": {"content": [_para(_run("first tab\n"))]}}},
        {"tabProperties": {"title": "Notes", "tabId": "t.2"},
         "documentTab": {"body": {"content": [_para(_run("second tab\n"))]}}},
    ]}
    out = run(gdocs.docs_read({"document_id": "DOC1"}, ctx))
    assert "--- TAB: Main (ID: t.1) ---" in out
    assert "--- TAB: Notes (ID: t.2) ---" in out
    assert "first tab" in out and "second tab" in out
    shape = run(gdocs.docs_structure({"document_id": "DOC1"}, ctx))
    assert "# Main" in shape and "# Notes" in shape


def test_one_tab_reads_as_the_document_without_a_tab_heading(ctx, gcall):
    gcall.answer["doc"] = {"title": "One tab", "tabs": [
        {"tabProperties": {"title": "Main", "tabId": "t.1"},
         "documentTab": {"body": {"content": [
             _para(_run("Heading\n"), style="HEADING_1"),
             _para(_run("body\n"))]}}}]}
    out = run(gdocs.docs_structure({"document_id": "DOC1"}, ctx))
    assert "# Heading" in out
    assert "# Main" not in out


# ---------- ids, offsets, refusals ----------

def test_a_document_url_is_accepted_where_an_id_is():
    assert gdocs.doc_id(
        "https://docs.google.com/document/d/1AbC-d_Ef/edit?tab=t.0"
    ) == "1AbC-d_Ef"
    assert gdocs.doc_id("https://docs.google.com/document/u/2/d/xyz/edit") \
        == "xyz"
    assert gdocs.doc_id(" DOC1 ") == "DOC1"
    with pytest.raises(gdocs.DocsError):
        gdocs.doc_id("   ")
    with pytest.raises(gdocs.DocsError):
        gdocs.doc_id("some words that are not an id")


def test_a_long_document_is_cut_with_the_offset_that_reads_on(
        ctx, gcall, monkeypatch):
    gcall.answer["doc"] = {"title": "Long", "body": {"content": [
        _para(_run("y" * (gdocs.BODY_CAP + 100)))]}}
    out = run(gdocs.docs_read({"document_id": "DOC1"}, ctx))
    assert f"offset={gdocs.BODY_CAP}" in out
    tail = run(gdocs.docs_read({"document_id": "DOC1",
                                "offset": gdocs.BODY_CAP}, ctx))
    assert "end of the document" in tail


def test_a_document_with_no_text_says_so(ctx, gcall):
    gcall.answer["doc"] = {"title": "Empty", "body": {"content": []}}
    out = run(gdocs.docs_read({"document_id": "DOC1"}, ctx))
    assert "no text" in out


def test_no_credential_names_the_three_secrets_instead_of_calling_google(
        ctx, tmp_path, gcall):
    secrets.configure(str(tmp_path / "empty"))
    with pytest.raises(gauth.GoogleError) as e:
        run(gdocs.docs_read({"document_id": "DOC1"}, ctx))
    for name in gauth.NAMES:
        assert name in e.value.msg
    assert gcall.calls == []
