"""The enrolment walk: a link, a page, a seed, a code, a delete.

Row 56's one open item. The pieces were each tested - `enrol_link` builds a
`/f/` URL, `_consent_form` renders the seed, `verify` accepts a code - but
nothing walked the LINK through the real HTTP route on a running server, and
the cell records that the issued link did not route to the enrolment handler
on the disposable instance. This is that walk, end to end, over the socket:

    enrol_link -> GET /f/<token> -> the seed page
               -> POST /f/<token> -> spent, enrolled
               -> GET /c/<token> on a gated approve -> the page asks for a code
               -> POST with a wrong code -> refused, gate still open
               -> POST with the real code -> approved

If it breaks, the failing step says which of the three it is: the link (no
`/f/` in it), the route (404 or the wrong page), or the handler (the page
renders but the gate is not spent).
"""
import asyncio
import json
import time
from urllib.parse import urlsplit

from solus import consent, secondfactor as sf
from solus.appapi import AppAPI
from solus.store import Store

PUBLIC = "https://solus.test"


async def _req(api, method, path, body=b"", headers=None):
    r, w = await asyncio.open_connection("127.0.0.1", api.port)
    h = {"Host": "solus.test", "Content-Length": str(len(body))}
    h.update(headers or {})
    w.write((f"{method} {path} HTTP/1.1\r\n"
             + "".join(f"{k}: {v}\r\n" for k, v in h.items())
             + "\r\n").encode() + body)
    await w.drain()
    resp = await r.read()
    w.close()
    head, _, payload = resp.partition(b"\r\n\r\n")
    return int(head.split()[1]), payload


def _form(fields: dict) -> bytes:
    from urllib.parse import urlencode
    return urlencode(fields).encode()


def _setup(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(sf, "_PATH", [str(data / "second_factor.seed")])
    consent.configure(str(data), PUBLIC, 900)
    store = Store(str(data))
    api = AppAPI(store, str(data), token="tok", port=0,
                 on_message=lambda item: None)
    return api, store, data


def test_the_enrolment_link_walks_to_a_working_factor(tmp_path, monkeypatch):
    api, store, data = _setup(tmp_path, monkeypatch)

    async def go():
        await api.start()
        try:
            link = sf.enrol_link(None)
            assert link.startswith(PUBLIC + "/f/"), link
            path = urlsplit(link).path

            # 1. the link routes to the seed page
            status, page = await _req(api, "GET", path)
            assert status == 200, (status, page[:400])
            assert b"otpauth://" in page, page[:400]
            assert b"name=\"code\"" not in page, "the seed page must not ask"

            # 2. the page's own submit spends the gate
            status, page = await _req(api, "POST", path, _form({"code": ""}))
            assert status == 200, (status, page[:400])
            assert b"Saved" in page, page[:400]
            assert sf.enrolled() is True
            # and the same link is spent: it says so, and shows no seed
            status, page = await _req(api, "GET", path)
            assert b"Already answered" in page, page[:400]
            assert b"otpauth://" not in page, "a spent link showed the seed"

            # 3. a gated approve asks for the code on the same server
            gate = consent.open_gate("approve", "rm -rf notes", card="c1",
                                     needs_factor=True)
            apath = urlsplit(gate["link"]).path
            status, page = await _req(api, "GET", apath)
            assert status == 200, (status, page[:400])
            assert b"name=\"code\"" in page, page[:400]

            # 4. a wrong code does not spend the gate
            status, page = await _req(api, "POST", apath, _form(
                {"decision": "approve", "choice": "once", "code": "000000"}))
            assert status == 200, (status, page[:400])
            assert b"did not work" in page, page[:400]
            assert consent.get(gate["id"])["state"] == "open"

            # 5. the real code approves it
            now = time.time()
            code = sf.code_at(sf._seed(), int(now // sf.STEP))
            status, page = await _req(api, "POST", apath, _form(
                {"decision": "approve", "choice": "once", "code": code}))
            assert status == 200, (status, page[:400])
            assert b"Approved" in page, page[:400]
            assert consent.get(gate["id"])["state"] != "open"
        finally:
            await api.stop()

    asyncio.run(go())


def test_with_no_public_link_the_refusal_says_what_to_fix(tmp_path, monkeypatch):
    """The other half of "the link did not route": when the box has no public
    origin at all there is no link to route, and "ask him to set one up" is
    not an answer to that - the owner cannot produce a page that does not
    exist. Measured 12-17: the line said only to ask him."""
    from test_core import make_app
    import json as _json

    app, srv = make_app(tmp_path, [])
    try:
        monkeypatch.setattr(sf, "_PATH",
                            [str(app.cfg.data_dir) + "/second_factor.seed"])
        consent.configure(str(app.cfg.data_dir), "", 900)
        assert consent.base_url() == ""
        assert sf.enrolled() is False
        needs, line = app._factor_for("rm -rf /home/sandbox/data/notes")
        assert needs is True, line
        assert "public_base_url" in line, line
        assert "nothing was deleted" in line.lower(), line
    finally:
        srv.stop()
