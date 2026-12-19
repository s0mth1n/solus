"""A PDF is parsed in the child every other format is parsed in.

read_document's PDF branch was the one reader that ran in the agent's own
process: it opened pypdf here because a PDF is answered as pages with a window
and a count, not as one blob of text. That was the reason, not a defence - a
deep object graph, a decompression bomb or a page count in the millions could
take the agent's memory, CPU or time with it, where a .docx of the same shape
was contained and killed.

The parse now goes through solus/untrusted.py like every other format, and the
window and the page meta come back from the child. These tests drive the real
reader and the real message path, and the proof that the parse is out of this
process is not a mock: pypdf is made unimportable here, and the PDF still
reads, because the child imports its own.
"""
import asyncio
import os
import sys
import time

import pytest
from fpdf import FPDF

from solus import docindex, docread, untrusted
from test_core import FakeTG, make_app, run


def _pdf(path, pages=3, line="the freight total is {n} rupees"):
    """A real PDF with text on every page."""
    d = FPDF()
    for i in range(pages):
        d.add_page()
        d.set_font("Helvetica", size=11)
        d.cell(0, 8, f"Page {i + 1}: " + line.format(n=1000 + i))
    d.output(str(path))
    return str(path)


def _many(path, pages):
    """A PDF with `pages` pages, written by hand: the point is the page tree,
    and building it must not take minutes (pypdf's own writer would)."""
    objs = {1: b"<< /Type /Catalog /Pages 2 0 R >>"}
    nxt = 100
    nodes = []
    per = 100
    assert pages % per == 0, "the page count has to divide into the tree"
    for _ in range(pages // per):
        node = nxt
        nxt += 1
        ids = list(range(nxt, nxt + per))
        nxt += per
        for pid in ids:
            objs[pid] = (b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 612 "
                         b"792] /Resources << >> >>" % node)
        objs[node] = (b"<< /Type /Pages /Parent 2 0 R /Kids [%s] /Count %d >>"
                      % (b" ".join(b"%d 0 R" % i for i in ids), per))
        nodes.append(node)
    objs[2] = (b"<< /Type /Pages /Kids [%s] /Count %d >>"
               % (b" ".join(b"%d 0 R" % n for n in nodes), pages))
    out = bytearray(b"%PDF-1.4\n")
    offs = []
    top = max(objs)
    for i in range(1, top + 1):
        offs.append(len(out))
        out += b"%d 0 obj\n" % i + objs.get(i, b"null") + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (top + 1)
    for o in offs:
        out += b"%010d 00000 n \n" % o
    out += (b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
            % (top + 1, xref))
    with open(str(path), "wb") as f:
        f.write(out)
    return str(path)


def _hostile_pdf(path):
    """A PDF that carries a launch action: the gate's own refusal shape."""
    with open(str(path), "wb") as f:
        f.write(b"%PDF-1.4\n1 0 obj << /OpenAction << /S /Launch /F "
                b"(calc.exe) >> >>\n%%EOF\n")
    return str(path)


def _child_pids():
    """The children of this process, from /proc: the child is a real process,
    so this is the thing to look at rather than a mock's call count."""
    me = os.getpid()
    out = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/stat") as f:
                fields = f.read().rsplit(") ", 1)[1].split()
            if int(fields[1]) == me:
                out.append(int(pid))
        except (OSError, IndexError, ValueError):
            continue
    return out


# 1. the parse is not in this process ---------------------------------------
def test_a_pdf_is_read_while_pypdf_cannot_be_imported_here(tmp_path,
                                                           monkeypatch):
    """The proof is the import: pypdf is unimportable in this process, and the
    document still reads - so the parse happened somewhere else."""
    path = _pdf(tmp_path / "notes.pdf", 2)
    monkeypatch.setitem(sys.modules, "pypdf", None)   # `from pypdf import ..`
    with pytest.raises(ImportError):                  # fails here, by design
        from pypdf import PdfReader                   # noqa: F401
    text, meta = docread.read_document(path)
    assert "freight total is 1000" in text, text
    assert meta["kind"] == "pages" and meta["total"] == 2, meta


def test_the_page_window_and_the_meta_come_back_from_the_child(tmp_path):
    """What the PDF branch exists for: which pages of how many, and whether
    there is more. It has to survive the move into the child unchanged."""
    path = _pdf(tmp_path / "big.pdf", 40)
    text, meta = docread.read_document(path, pages=(31, 40))
    assert meta == {"kind": "pages", "from": 31, "to": 40, "total": 40,
                    "more": False, "size": os.path.getsize(path)}, meta
    assert text.startswith("Page 31:"), text[:40]
    text, meta = docread.read_document(path)
    assert meta["from"] == 1 and meta["to"] == 30 and meta["more"] is True


def test_a_scan_with_no_text_layer_is_still_called_a_scan(tmp_path):
    """The scanned note is the reader's, and it survives the move: an empty
    read is not content the model is asked about."""
    d = FPDF()
    for _ in range(2):
        d.add_page()            # pages with no text at all: a scan's shape
    d.output(str(tmp_path / "scan.pdf"))
    text, _meta = docread.read_document(str(tmp_path / "scan.pdf"))
    assert text.startswith("(this PDF looks scanned:"), text
    assert docread.unreadable_reason(text) == "looks scanned"


# 2. the child's limits are what bite --------------------------------------
def test_a_pdf_too_heavy_to_parse_is_killed_by_the_childs_cpu_limit(
        tmp_path, monkeypatch):
    """RLIMIT_CPU, driven down so the test does not wait twenty seconds: the
    child is killed mid-parse and the sentence says the reader stopped. What
    must not happen is the agent being the thing that stops."""
    path = _many(tmp_path / "many.pdf", 30000)
    monkeypatch.setattr(untrusted, "CPU_S", 1)
    t0 = time.time()
    text, _meta = docread.read_document(path)
    secs = time.time() - t0
    assert text.startswith("(refused:"), text
    assert "could not be read safely" in text, text
    assert "code -" in text, text           # killed by a signal, not a traceback
    assert secs < untrusted.TIMEOUT_S, secs
    # and this process is alive, still able to read a normal document
    monkeypatch.undo()
    good = _pdf(tmp_path / "good.pdf", 2)
    assert "freight total is 1000" in docread.read_document(good)[0]


def test_a_pdf_too_heavy_to_parse_is_stopped_by_the_childs_memory_limit(
        tmp_path, monkeypatch):
    """RLIMIT_AS. Where the kill lands depends on which allocation fails - the
    process can die by signal or pypdf can turn the MemoryError into its own
    read error - so the assertion is on the outcome that matters: nothing is
    returned as content, and this process is still here."""
    path = _many(tmp_path / "many.pdf", 30000)
    monkeypatch.setattr(untrusted, "MEM_MB", 120)
    text, _meta = docread.read_document(path)
    assert text.startswith(("(refused:", "(could not read:")), text
    assert "freight total" not in text
    monkeypatch.undo()
    good = _pdf(tmp_path / "good.pdf", 2)
    assert "freight total is 1000" in docread.read_document(good)[0]


def test_a_pdf_past_the_page_cap_is_refused_by_its_page_count(tmp_path):
    """An enormous page count is a refusal with the number in it, not a
    half-read document and not a silent empty answer."""
    path = _many(tmp_path / "many.pdf", 400)
    text, _meta = docread.read_document(path)
    assert text.startswith("(refused:"), text
    assert "400 pages" in text and "limit 300" in text, text


# 3. the agent keeps answering while the parse runs ------------------------
def test_the_agent_answers_while_the_pdf_parse_is_still_running(tmp_path):
    """THE POINT OF THE MOVE. The read is off the loop (asyncio.to_thread) and
    the parse is in a child, so a turn that arrives while an expensive PDF is
    being read is answered while it is still being read. Run inline, the
    parse would hold the loop and the second turn would wait for it."""
    app, srv = make_app(tmp_path, [{"content": "Still here."},
                                   {"content": "Still here."}])
    path = _many(tmp_path / "many.pdf", 30000)

    async def scenario():
        loop = asyncio.get_running_loop()
        reading = asyncio.create_task(asyncio.to_thread(
            docread.read_document, path))
        # wait until the child exists, so "during the parse" is measured on
        # the parse itself rather than on a guess about timing
        deadline = loop.time() + 20
        while not _child_pids() and loop.time() < deadline:
            await asyncio.sleep(0.01)
        assert _child_pids(), "no child process was started"
        t0 = loop.time()
        await app.handle({"text": "how are you", "message_id": 1})
        answered_in = loop.time() - t0
        still_reading = not reading.done()
        text, _meta = await reading
        return answered_in, still_reading, text

    try:
        answered_in, still_reading, text = run(scenario())
    finally:
        srv.stop()
    assert still_reading, ("the parse had already finished: this proves "
                           "nothing about answering during it")
    assert answered_in < 2.0, f"the turn took {answered_in:.2f}s"
    assert text.startswith("(refused:"), text
    assert "30000 pages" in text, text
    assert [b for k, b in app.tg.sent if k == "text"] == ["Still here."]


# 4. the refusal gate still holds on the moved path ------------------------
def test_a_refused_pdf_is_said_plainly_and_the_model_is_never_asked(tmp_path):
    """The gate from the unreadable-file lane: a file nothing opened is said,
    never answered from a guess. A PDF that runs something used to be parsed
    here anyway; now it is refused, and the refusal is the plain line."""
    app, srv = make_app(tmp_path, [{"content": "unused"}])
    path = _hostile_pdf(tmp_path / "run.pdf")
    data = open(path, "rb").read()

    class TG(FakeTG):
        async def file_bytes(self, fid):
            return data

    app.tg = TG()
    try:
        run(app.handle({"text": "what does it say?", "message_id": 1,
                        "document_file_id": "f1", "document_name": "run.pdf"}))
        asked = list(srv.requests)
    finally:
        srv.stop()
    lines = [b for k, b in app.tg.sent if k == "text"]
    assert lines, "he was told nothing"
    assert lines[-1].startswith("I couldn't read run.pdf:"), lines
    assert "runs in it" in lines[-1], lines
    assert asked == [], "the model was asked about a file nothing opened"


def test_a_refusal_survives_the_gate_as_a_reason(tmp_path):
    """unreadable_reason is what the gate reads; a refusal must come back as a
    reason rather than as the document's contents."""
    path = _hostile_pdf(tmp_path / "run.pdf")
    text, _meta = docread.read_document(path)
    assert docread.unreadable_reason(text).startswith("run.pdf is a PDF")


# 5. the index is not a second parser --------------------------------------
def test_the_document_index_reads_a_pdf_in_the_child_too(tmp_path, monkeypatch):
    """Indexing happens on the same inbound path, one line after the read: it
    walked pypdf in this process, so the containment the read got was undone
    immediately. It asks the same child now."""
    from solus.store import Store
    st = Store(str(tmp_path))
    try:
        path = _pdf(tmp_path / "notes.pdf", 2)
        monkeypatch.setitem(sys.modules, "pypdf", None)
        out = docindex.index_document(st, path, "notes.pdf")
        assert out["ok"] and out["pages"] == 2, out
    finally:
        st.close()
