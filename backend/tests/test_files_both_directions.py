"""Files out and files in, through the real channel code.

A tiny local HTTP server stands in for graph.facebook.com: it answers the
media-id lookup, the blob, the upload and the send, so the two real GETs of
a document fetch and the multipart upload of a document send are covered
with no network and no flake (12-16).
"""

import asyncio
import json
import zipfile

from test_core import make_app, run
from test_whatsapp import creds
from stick import docread
from stick import whatsapp as wa
from stick.telegram import Telegram

PDF = (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
       b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
       b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]>>endobj\n"
       b"trailer<</Root 1 0 R>>\n%%EOF\n")

DOCX = {
    "word/document.xml": (
        '<?xml version="1.0"?><w:document xmlns:w="http://schemas.'
        'openxmlformats.org/wordprocessingml/2006/main"><w:body>'
        "<w:p><w:r><w:t>Quote 2026-12-16</w:t></w:r></w:p>"
        "<w:p><w:r><w:t>Two coats, Rs 4,200.</w:t></w:r></w:p>"
        "</w:body></w:document>"),
    "[Content_Types].xml": (
        '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats'
        '.org/package/2006/content-types"><Default Extension="xml" '
        'ContentType="application/xml"/><Override PartName="/word/'
        'document.xml" ContentType="application/vnd.openxmlformats-'
        'officedocument.wordprocessingml.document.main+xml"/></Types>'),
}


class FakeGraphHTTP:
    """graph.facebook.com, as much of it as a file needs: the media-id
    lookup, the blob, the upload and the send. Every request body is read
    before the answer is written, so a multipart upload is never cut off."""

    def __init__(self):
        self.blob = b""
        self.uploads = []          # (filename, bytes)
        self.messages = []         # parsed JSON bodies
        self.gets = []
        self.server = None
        self.port = 0

    async def start(self):
        self.server = await asyncio.start_server(self._cb, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def stop(self):
        self.server.close()
        await self.server.wait_closed()

    def _reply(self, writer, code, body: bytes, ctype: str) -> None:
        writer.write(b"HTTP/1.1 %d OK\r\nContent-Type: %s\r\n"
                     b"Content-Length: %d\r\nConnection: close\r\n\r\n"
                     % (code, ctype.encode(), len(body)) + body)

    async def _cb(self, reader, writer):
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = await reader.read(65536)
            if not chunk:
                writer.close()
                return
            head += chunk
        raw, _, rest = head.partition(b"\r\n\r\n")
        method, target, _ = raw.split(b"\r\n")[0].decode().split(" ")
        headers = {}
        for ln in raw.split(b"\r\n")[1:]:
            if b":" in ln:
                k, v = ln.split(b":", 1)
                headers[k.strip().lower().decode()] = v.strip().decode()
        need = int(headers.get("content-length", "0") or 0)
        while len(rest) < need:
            chunk = await reader.read(65536)
            if not chunk:
                break
            rest += chunk
        body = rest[:need]

        if method == "GET" and target.endswith("/blob"):
            self.gets.append(target)
            self._reply(writer, 200, self.blob, "application/octet-stream")
        elif method == "GET":
            self.gets.append(target)
            payload = json.dumps(
                {"url": f"http://127.0.0.1:{self.port}/blob"}).encode()
            self._reply(writer, 200, payload, "application/json")
        elif method == "POST" and target.endswith("/media"):
            self.uploads.append(body)
            self._reply(writer, 200, b'{"id":"media-1"}', "application/json")
        else:
            self.messages.append(json.loads(body or b"{}"))
            self._reply(writer, 200, b'{"messages":[{"id":"m1"}]}',
                        "application/json")
        await writer.drain()
        writer.close()


class RecordingTG(Telegram):
    def __init__(self):
        super().__init__("tok", [1])
        self.calls = []

    async def _post(self, method, **kw):
        files = {}
        for k, v in (kw.get("files") or {}).items():
            name, payload = v[0], v[1]
            size = len(payload) if isinstance(payload, bytes) else len(
                payload.read())
            files[k] = (name, size)
        self.calls.append((method, kw.get("data"), files))
        return {"message_id": 1}


def test_a_pdf_leaves_as_a_pdf_on_both_doors(tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, {})
    pdf = tmp_path / "tmp9f3a.pdf"
    pdf.write_bytes(PDF)
    try:
        tg = RecordingTG()
        assert run(tg.send_document(str(pdf), caption="Your quote",
                                    name="quote-2026-12-16.pdf")) is True
        method, data, files = tg.calls[-1]
        assert method == "sendDocument"
        assert files["document"] == ("quote-2026-12-16.pdf", len(PDF)), files
        assert data["caption"] == "Your quote"

        graph = None

        async def go():
            nonlocal graph
            graph = await FakeGraphHTTP().start()
            monkeypatch.setattr(wa, "GRAPH", f"http://127.0.0.1:{graph.port}")
            ch = wa.WhatsApp(creds(), app.store)
            ch.to = "919000000001"
            ok = await ch.send_document(str(pdf), caption="Your quote",
                                        name="quote-2026-12-16.pdf")
            await ch.close()
            return ok

        assert run(go()) is True
        assert len(graph.uploads) == 1, "no upload happened"
        upload = graph.uploads[0]
        assert b"quote-2026-12-16.pdf" in upload, upload[:400]
        assert PDF in upload, "the bytes of the file did not reach the upload"
        doc = [m for m in graph.messages if m.get("type") == "document"]
        assert doc, graph.messages
        assert doc[0]["document"]["filename"] == "quote-2026-12-16.pdf"
        assert doc[0]["document"]["caption"] == "Your quote"
        asyncio.run(graph.stop())
    finally:
        srv.stop()


def test_a_document_he_sends_is_fetched_and_read(tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, {})
    docx = tmp_path / "quote.docx"
    with zipfile.ZipFile(docx, "w") as z:
        for k, v in DOCX.items():
            z.writestr(k, v)
    try:
        graph = None

        async def go():
            nonlocal graph
            graph = await FakeGraphHTTP().start()
            graph.blob = docx.read_bytes()
            monkeypatch.setattr(wa, "GRAPH", f"http://127.0.0.1:{graph.port}")
            ch = wa.WhatsApp(creds(), app.store)
            data = await ch.file_bytes("wa:1234")
            await ch.close()
            return data

        data = run(go())
        assert data == docx.read_bytes(), "the bytes he sent were not fetched"
        # the real two-step: the media id resolved, then the blob fetched
        assert len(graph.gets) == 2, graph.gets
        assert graph.gets[0].endswith("/1234"), graph.gets
        assert graph.gets[1].endswith("/blob"), graph.gets
        asyncio.run(graph.stop())

        text = docread.extract_text(str(docx))
        assert "Quote 2026-12-16" in text and "Rs 4,200" in text, text

        broken = tmp_path / "broken.docx"
        broken.write_bytes(b"not a zip at all")
        said = docread.extract_text(str(broken))
        assert said.startswith("("), said        # a reason, not silence
    finally:
        srv.stop()
