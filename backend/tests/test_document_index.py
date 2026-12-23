"""A question about a file he sent gets the passage and the page.

The chunker and the tiebreak rules are ported from AstrBot's
astrbot/core/knowledge_base (MIT); the cases marked "theirs" are their tests.
"""
import os

from fpdf import FPDF

from stick import docindex
from test_core import make_app, run, tool_texts


def pdf(path, pages):
    doc = FPDF()
    for i, line in enumerate(pages):
        doc.add_page()
        doc.set_font("Helvetica", size=11)
        doc.cell(0, 8, line)
    doc.output(str(path))
    return str(path)


def test_their_recursive_case_overlap_stays_within_the_chunk_size():
    """theirs: RecursiveCharacterChunker at 50/20 never exceeds 50."""
    text = "\n\n".join(f"p{i}-" + "a" * 35 for i in range(6))
    chunks = docindex.chunk_text(text, chunk_size=50, chunk_overlap=20)
    assert len(chunks) > 1
    assert all(len(c["text"]) <= 50 for c in chunks), [len(c["text"]) for c in chunks]


def test_their_fixed_size_case_walks_with_overlap():
    """theirs: size 5 overlap 3 over abcdefgh is three chunks."""
    got = docindex._by_character("abcdefgh", 5, 3)
    assert got == ["abcde", "cdefg", "efgh"], got


def test_the_page_travels_with_the_chunk():
    """Our addition: their chunker has no page, ours is told which one it is
    chunking, because a citation that says page 1 on a 40-page file is worse
    than none."""
    chunks = docindex.chunk_text("the freight total is 1000 rupees", page=7)
    assert chunks and all(c["page"] == 7 for c in chunks), chunks


def test_a_question_finds_the_passage_and_cites_the_page(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    try:
        path = pdf(tmp_path / "invoice.pdf",
                   ["Page one about shipping.", "Page two about packing.",
                    "The freight total is 4291 rupees."])
        got = docindex.index_document(app.store, path, "invoice.pdf")
        hits = app.store.search_documents("freight")
    finally:
        srv.stop()
    assert got["ok"] is True and got["pages"] == 3, got
    assert hits, "nothing found"
    top = hits[0]
    assert top["document"] == "invoice.pdf"
    assert top["page"] == 3, top
    assert "4291" in top["text"], top
    line = docindex.cite(top)
    assert "invoice.pdf page 3" in line, line


def test_two_equal_hits_come_back_in_a_stable_order(tmp_path):
    """theirs: the tiebreak is the chunk id, so the same question twice gives
    the same order."""
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    try:
        app.store.index_chunks("a.txt", "/a.txt", [
            {"text": "alpha beta", "page": 1, "idx": 0},
            {"text": "alpha beta", "page": 2, "idx": 1}])
        first = app.store.search_documents("alpha")
        second = app.store.search_documents("alpha")
    finally:
        srv.stop()
    assert [h["chunk_id"] for h in first] == [h["chunk_id"] for h in second]
    assert len(first) == 2, first


def test_re_indexing_a_document_replaces_it_rather_than_doubling_it(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    try:
        path = pdf(tmp_path / "note.pdf", ["the freight total is 1000 rupees"])
        docindex.index_document(app.store, path, "note.pdf")
        docindex.index_document(app.store, path, "note.pdf")
        hits = app.store.search_documents("freight")
    finally:
        srv.stop()
    assert len(hits) == 1, hits


def test_a_file_with_nothing_readable_says_so(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    try:
        path = tmp_path / "empty.pdf"
        path.write_bytes(b"")
        got = docindex.index_document(app.store, str(path), "empty.pdf")
    finally:
        srv.stop()
    assert got["ok"] is False and got["error"], got


def test_a_file_he_sends_is_searchable_from_chat(tmp_path):
    """The front door: send a document, then ask about it."""
    from test_core import FakeTG

    app, srv = make_app(tmp_path, {"front": [
        {"content": "It says 4291 rupees."},
        {"tool_calls": [("his_things", {"kind": "docs", "words": "freight"})]},
        {"content": "ok"}], "worker": []})
    path = pdf(tmp_path / "invoice.pdf",
               ["Shipping notes.", "Packing notes.",
                "The freight total is 4291 rupees."])
    data = open(path, "rb").read()

    class TG(FakeTG):
        async def file_bytes(self, fid):
            return data

    app.tg = TG()
    try:
        run(app.handle({"text": "what does it say?", "message_id": 1,
                        "document_file_id": "f1",
                        "document_name": "invoice.pdf"}))
        run(app.handle({"text": "what does the invoice say about freight?",
                        "message_id": 2}))
        said = tool_texts(srv)
    finally:
        srv.stop()
    assert any("invoice.pdf page 3" in t for t in said), said
    assert any("4291" in t for t in said), said


def test_docs_with_no_query_lists_the_files_he_sent(tmp_path):
    app, srv = make_app(tmp_path, {"front": [
        {"tool_calls": [("his_things", {"kind": "docs"})]},
        {"content": "ok"},
        {"tool_calls": [("his_things", {"kind": "docs"})]},
        {"content": "ok"}], "worker": []})
    try:
        run(app.handle({"text": "what files have I sent you?",
                        "message_id": 1}))
        empty = tool_texts(srv)[0]
        path = pdf(tmp_path / "invoice.pdf", ["The freight total is 4291."])
        docindex.index_document(app.store, path, "invoice.pdf")
        run(app.handle({"text": "what files can you search?",
                        "message_id": 2}))
        listed = tool_texts(srv)[1]
    finally:
        srv.stop()
    assert "not indexed anything yet" in empty, empty
    assert "invoice.pdf" in listed, listed
    assert "Say what you are looking for" in listed, listed


def test_each_page_is_cited_as_the_page_it_is_on(tmp_path):
    """Not "page 1 for everything": three different phrases, three different
    pages, on a six-page document."""
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    try:
        path = pdf(tmp_path / "invoice.pdf",
                   ["Cover page.", "Packing list for the Pune shipment.",
                    "Terms and conditions.", "Insurance details.",
                    "The freight total is 4291 rupees.", "Signatures."])
        docindex.index_document(app.store, path, "invoice.pdf")
        got = {}
        for q, page in (("freight", 5), ("packing", 2), ("insurance", 4)):
            hits = app.store.search_documents(q)
            got[q] = (hits[0]["page"], hits[0]["text"])
    finally:
        srv.stop()
    assert got["freight"][0] == 5, got
    assert got["packing"][0] == 2, got
    assert got["insurance"][0] == 4, got
    assert "4291" in got["freight"][1]


def _inbox(tmp_path):
    inbox = tmp_path / "data" / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    return inbox


def test_backfill_indexes_what_is_already_in_his_folder(tmp_path):
    app, srv = make_app(tmp_path / "data", [{"content": "ok"}])
    inbox = _inbox(tmp_path)
    pdf(inbox / "old-invoice.pdf", ["The freight total is 4291 rupees."])
    try:
        got = docindex.backfill(app.store, str(app.cfg.data_dir))
        hits = app.store.search_documents("freight")
    finally:
        srv.stop()
    assert got["indexed"] == 1, got
    assert hits and hits[0]["document"] == "old-invoice.pdf", hits


def test_a_file_over_the_per_file_cap_is_refused_by_name_not_skipped(tmp_path):
    app, srv = make_app(tmp_path / "data", [{"content": "ok"}])
    inbox = _inbox(tmp_path)
    big = inbox / "huge.txt"
    with open(big, "wb") as f:
        f.write(b"x" * (3 * 1024 * 1024))
    try:
        got = docindex.backfill(app.store, str(app.cfg.data_dir),
                                file_mb=1)
    finally:
        srv.stop()
    assert got["indexed"] == 0, got
    assert got["refused"] and "over the 1 MB" in got["refused"][0]["why"], got


def test_the_total_budget_stops_the_pass_and_says_there_is_more(tmp_path):
    app, srv = make_app(tmp_path / "data", [{"content": "ok"}])
    inbox = _inbox(tmp_path)
    for i in range(3):
        with open(inbox / f"f{i}.txt", "w") as f:
            f.write(("the freight total is 1000 rupees\n" * 2000))
    try:
        got = docindex.backfill(app.store, str(app.cfg.data_dir), total_mb=0)
    finally:
        srv.stop()
    assert got["indexed"] == 0, got
    assert got["more"] is True, got


def test_a_second_pass_does_not_redo_the_first(tmp_path):
    """Resumable: what was done is written down, so a pass that stops does not
    start over."""
    app, srv = make_app(tmp_path / "data", [{"content": "ok"}])
    inbox = _inbox(tmp_path)
    for i in range(3):
        pdf(inbox / f"doc{i}.pdf", [f"The freight total is {1000 + i} rupees."])
    try:
        first = docindex.backfill(app.store, str(app.cfg.data_dir),
                                  seconds=0.0)      # one file, then stop
        second = docindex.backfill(app.store, str(app.cfg.data_dir))
        third = docindex.backfill(app.store, str(app.cfg.data_dir))
        chunks = app.store.db.execute(
            "SELECT count(*) c FROM document_chunks").fetchone()["c"]
    finally:
        srv.stop()
    assert first["indexed"] == 1 and first["more"] is True, first
    assert second["indexed"] == 2, second
    assert third["indexed"] == 0, third
    assert chunks == 3, chunks


def test_docs_backfill_walks_his_existing_folder(tmp_path):
    """The row: files already there are invisible until something walks them,
    and the answer says what it did and how much of the budget is used."""
    app, srv = make_app(tmp_path / "data", {"front": [
        {"tool_calls": [("his_things", {"kind": "docs",
                                        "words": "backfill"})]},
        {"content": "ok"},
        {"tool_calls": [("his_things", {"kind": "docs", "words": "freight"})]},
        {"content": "ok"}], "worker": []})
    inbox = _inbox(tmp_path)
    pdf(inbox / "old-invoice.pdf", ["The freight total is 4291 rupees."])
    try:
        run(app.handle({"text": "index the files already in my folder",
                        "message_id": 1}))
        said = tool_texts(srv)[0]
        run(app.handle({"text": "what do they say about freight?",
                        "message_id": 2}))
        found = tool_texts(srv)[1]
    finally:
        srv.stop()
    assert "indexed 1 files" in said, said
    assert "MB" in said, said
    assert "old-invoice.pdf page 1" in found, found


def test_a_rebuild_does_not_lose_the_documents(tmp_path):
    """The chunks are the record and the index is derived from them: a rebuild
    that drops the index has to put the documents back, or a document that was
    indexed reads as one that was never seen."""
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    try:
        path = pdf(tmp_path / "invoice.pdf", ["The freight total is 4291."])
        docindex.index_document(app.store, path, "invoice.pdf")
        app.store.db.execute("DROP TABLE document_fts")
        app.store.db.execute(
            "CREATE VIRTUAL TABLE document_fts USING fts5(text, "
            "content='document_chunks', content_rowid='id', "
            "tokenize='porter')")
        app.store.db.commit()
        assert app.store.search_documents("freight") == []
        n = app.store.rebuild_vault_fts()
        hits = app.store.search_documents("freight")
    finally:
        srv.stop()
    assert n >= 1, n
    assert hits and hits[0]["document"] == "invoice.pdf", hits


def test_a_store_that_opens_with_chunks_and_no_index_rebuilds_it(tmp_path):
    """The boot path: chunks present, index gone - which is what an upgrade or
    a deleted index looks like - and search works after the open."""
    from stick.store import Store
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    try:
        path = pdf(tmp_path / "invoice.pdf", ["The freight total is 4291."])
        docindex.index_document(app.store, path, "invoice.pdf")
        app.store.db.execute("DROP TABLE document_fts")
        app.store.db.execute(
            "CREATE VIRTUAL TABLE document_fts USING fts5(text, "
            "content='document_chunks', content_rowid='id', "
            "tokenize='porter')")
        app.store.db.commit()
        app.store.close()
    finally:
        srv.stop()
    st = Store(str(tmp_path))
    try:
        hits = st.search_documents("freight")
    finally:
        st.close()
    assert hits and hits[0]["document"] == "invoice.pdf", hits


def test_a_listing_that_is_cut_says_how_many_it_left_out(tmp_path):
    """list_files was silently capped at 100 once; the same defect with a
    different name is a /docs listing that stops at ten and says nothing."""
    app, srv = make_app(tmp_path, {"front": [
        {"tool_calls": [("his_things", {"kind": "docs"})]},
        {"content": "ok"},
        {"tool_calls": [("his_things", {"kind": "docs", "words": "freight"})]},
        {"content": "ok"}], "worker": []})
    try:
        for i in range(12):
            app.store.index_chunks(f"doc{i}.txt", f"/doc{i}.txt",
                                   [{"text": f"note {i} about freight",
                                     "page": 1, "idx": 0}])
        run(app.handle({"text": "what files can you search?",
                        "message_id": 1}))
        listed = tool_texts(srv)[0]
        run(app.handle({"text": "what do they say about freight?",
                        "message_id": 2}))
        found = tool_texts(srv)[1]
    finally:
        srv.stop()
    assert "And 2 more" in listed, listed
    assert "more match" in found, found


def test_re_indexing_leaves_no_stale_terms_in_the_index(tmp_path):
    """The index is the thing searched, so the assertion is on the index
    itself: a raw MATCH for a term that only the old version had must find
    nothing. A hit count through search_documents cannot see this, because it
    joins the index to the chunks and an orphan row is filtered out."""
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    try:
        app.store.index_chunks("a.txt", "/a.txt", [
            {"text": "uniqueterm1 about freight", "page": 1, "idx": 0}])
        app.store.index_chunks("a.txt", "/a.txt", [
            {"text": "something else entirely", "page": 1, "idx": 0}])
        stale = app.store.db.execute(
            "SELECT rowid FROM document_fts WHERE document_fts MATCH ?",
            ("uniqueterm1",)).fetchall()
        live = app.store.db.execute(
            "SELECT rowid FROM document_fts WHERE document_fts MATCH ?",
            ("entirely",)).fetchall()
        chunks = app.store.db.execute(
            "SELECT count(*) c FROM document_chunks").fetchone()["c"]
    finally:
        srv.stop()
    assert stale == [], [dict(r) for r in stale]
    assert live, "the new text is not in the index"
    assert chunks == 1, chunks


def test_the_integrity_check_notices_an_index_row_with_no_chunk(tmp_path):
    """FTS5's own check, with the argument that compares an external content
    index against its table: an orphan index row is a document that reads as
    seen and cannot be found."""
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    try:
        app.store.index_chunks("a.txt", "/a.txt", [
            {"text": "alpha beta", "page": 1, "idx": 0}])
        clean = app.store.document_fts_intact()
        app.store.db.execute(
            "INSERT INTO document_fts(rowid, text) VALUES (999, 'ghost term')")
        app.store.db.commit()
        broken = app.store.document_fts_intact()
        found = app.store.search_documents("ghost")
    finally:
        srv.stop()
    assert clean is True
    assert broken is False, "the check did not notice the orphan"
    assert found == [] or found[0]["chunk_id"] != 999, found


def test_a_store_that_opens_with_a_broken_index_rebuilds_it(tmp_path):
    """The boot path uses that check rather than only asking whether the index
    is empty: an index that is present but wrong is the case that matters."""
    from stick.store import Store
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    try:
        # a message as well, so the vault index is not empty: otherwise boot
        # runs rebuild_vault_fts for its own emptiness reason and repairs the
        # documents on the way through, and this test would pass without the
        # document clause at all - which is every real box but not this one
        app.store.add_message("main", "user", "a message that fills the vault")
        path = pdf(tmp_path / "invoice.pdf", ["The freight total is 4291."])
        docindex.index_document(app.store, path, "invoice.pdf")
        app.store.db.execute(
            "INSERT INTO document_fts(rowid, text) VALUES (999, 'ghost term')")
        app.store.db.commit()
        assert app.store.document_fts_intact() is False
        app.store.close()
    finally:
        srv.stop()
    st = Store(str(tmp_path))
    try:
        intact = st.document_fts_intact()
        hits = st.search_documents("freight")
        ghost = st.search_documents("ghost")
    finally:
        st.close()
    assert intact is True, "the boot did not repair the index"
    assert hits and hits[0]["document"] == "invoice.pdf", hits
    assert ghost == [], ghost


def test_the_vault_index_is_checked_for_drift_too(tmp_path):
    """The hole the document row closed was open for the vault as well: a row
    whose index entry goes missing while the index is still non-empty was
    never noticed, because the boot only asked whether the index was empty."""
    from stick.store import Store
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    try:
        app.store.remember("fact", "the invoice was paid on the 14th")
        assert app.store.vault_fts_intact() is True
        row = app.store.db.execute(
            "SELECT id FROM memory ORDER BY id DESC LIMIT 1").fetchone()
        app.store.db.execute(
            "DELETE FROM vault_fts WHERE source='memory' AND "
            "CAST(ref AS INTEGER) = ?", (row["id"],))
        app.store.db.commit()
        assert app.store.vault_fts_intact() is False
        app.store.close()
    finally:
        srv.stop()
    st = Store(str(tmp_path))
    try:
        intact = st.vault_fts_intact()
        hits = st.db.execute(
            "SELECT count(*) c FROM vault_fts WHERE vault_fts MATCH ?",
            ("invoice",)).fetchone()["c"]
    finally:
        st.close()
    assert intact is True, "boot did not repair the vault index"
    assert hits >= 1, hits


def test_an_index_entry_with_no_row_is_drift_as_well(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    try:
        app.store.remember("fact", "the invoice was paid on the 14th")
        app.store.db.execute(
            "INSERT INTO vault_fts(source, ref, text) "
            "VALUES ('memory', '99999', 'a fact that does not exist')")
        app.store.db.commit()
        got = app.store.vault_fts_intact()
    finally:
        srv.stop()
    assert got is False


def test_the_vault_check_is_cheap_on_a_real_history(tmp_path):
    """The check runs on every boot, so it is a count per source rather than a
    per-row NOT EXISTS: on 8,000 messages the old form took 7.95 s and the
    count form takes milliseconds."""
    import time
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    try:
        app.store.db.executemany(
            "INSERT INTO messages (session, role, content, ts) "
            "VALUES ('main', 'user', ?, 0)",
            [(f"message {i} about the freight total",) for i in range(8000)])
        app.store.db.commit()
        app.store.rebuild_vault_fts()
        t0 = time.time()
        got = app.store.vault_fts_intact()
        took = time.time() - t0
    finally:
        srv.stop()
    assert got is True
    assert took < 0.5, f"the check took {took:.2f}s on 8,000 messages"


def test_a_message_with_no_text_does_not_make_the_index_unfixable(tmp_path):
    """The write path skips a message whose text is empty, so a check that
    counted every row would call the index broken right after an empty line -
    and a rebuild re-derives the same rows, skips them again, and leaves the
    count disagreeing, so every boot would rebuild and still be told it is
    broken. The count asks what the indexer asks: of the rows with text, is
    one missing its entry? Asked here with no rebuild in between, which is the
    state right after the write."""
    from stick.store import Store
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    try:
        app.store.add_message("main", "user", "a real message")
        app.store.add_message("main", "user", "")
        app.store.add_message("main", "user", "   \n\t ")
        intact = app.store.vault_fts_intact()
        app.store.close()
    finally:
        srv.stop()
    st = Store(str(tmp_path))
    try:
        again = st.vault_fts_intact()
    finally:
        st.close()
    assert intact is True, "an empty message made the index look broken"
    assert again is True
