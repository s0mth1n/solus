"""The Files page has something to draw.

The app could fetch a file by name and had no way to find one: a file in the
inbox, a file in out/, and a split set were all real and none of them were
listed. GET /v1/files lists what is actually on the box - name, size, when,
where it came from - presents a split set as one entry with its parts under it
and the join line, and never lists anything outside the data folder.
"""

import asyncio
import json
import os
import time
import urllib.error
import urllib.request

from stick import appapi
from test_core import make_app


def api_for(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    app.cfg.app_port = 0
    api = appapi.register(app)
    return app, api, srv


def get(api, path, token):
    req = urllib.request.Request(
        f"http://127.0.0.1:{api.port}{path}",
        headers={"Authorization": "Bearer " + token})
    last = None
    for _ in range(50):                 # the listener may still be binding
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return json.loads(r.read().decode())
        except urllib.error.URLError as e:
            last = e
            time.sleep(0.05)
    raise last


def listing(tmp_path, make):
    app, api, srv = api_for(tmp_path)
    make(app)
    tok = (tmp_path / "app_token").read_text().strip()

    async def go():
        await api.start()
        try:
            return await asyncio.to_thread(get, api, "/v1/files", tok)
        finally:
            await api.stop()
            srv.stop()

    return asyncio.run(go())


def test_it_lists_a_delivered_file_with_name_size_and_when(tmp_path):
    def make(app):
        out = os.path.join(str(app.cfg.data_dir), "out")
        os.makedirs(out, exist_ok=True)
        with open(os.path.join(out, "report.pdf"), "wb") as f:
            f.write(b"%PDF-1.4 hello")

    got = listing(tmp_path, make)
    names = [f["name"] for f in got["files"]]
    assert "report.pdf" in names, got
    one = [f for f in got["files"] if f["name"] == "report.pdf"][0]
    assert one["size"] == len(b"%PDF-1.4 hello"), one
    assert one["when"] > 0 and one["kind"] == "delivered", one
    assert one["url"] == "/v1/file/report.pdf", one


def test_it_lists_a_file_he_sent_in(tmp_path):
    def make(app):
        inbox = os.path.join(str(app.cfg.data_dir), "inbox")
        os.makedirs(inbox, exist_ok=True)
        with open(os.path.join(inbox, "1700000000-note.txt"), "w") as f:
            f.write("hello there")

    got = listing(tmp_path, make)
    kinds = {f["name"]: f["kind"] for f in got["files"]}
    assert kinds.get("1700000000-note.txt") == "inbox", got


def test_a_split_set_is_one_entry_with_its_parts_and_the_join_line(tmp_path):
    def make(app):
        parts = os.path.join(str(app.cfg.data_dir), "out", "split")
        os.makedirs(parts, exist_ok=True)
        for i, body in ((1, b"aaaa"), (2, b"bb")):
            with open(os.path.join(parts, f"bundle.zip.part{i}of2"),
                      "wb") as f:
                f.write(body)

    got = listing(tmp_path, make)
    assert len(got["split_sets"]) == 1, got
    one = got["split_sets"][0]
    assert one["name"] == "bundle.zip", one
    assert [p["name"] for p in one["parts"]] == ["bundle.zip.part1of2",
                                                 "bundle.zip.part2of2"], one
    assert one["size"] == 6, one
    assert one["join"] == "cat bundle.zip.part* > bundle.zip", one
    # and the parts are not also listed as files he can open on their own
    assert not any(".part" in f["name"] for f in got["files"]), got


def test_it_lists_nothing_from_outside_the_data_folder(tmp_path):
    outside = tmp_path.parent / "outside-secret.txt"
    outside.write_text("hunter2")

    def make(app):
        link = os.path.join(str(app.cfg.data_dir), "out", "leak.txt")
        os.makedirs(os.path.dirname(link), exist_ok=True)
        os.symlink(str(outside), link)

    got = listing(tmp_path, make)
    assert not any(f["name"] == "leak.txt" for f in got["files"]), got
    assert "hunter2" not in json.dumps(got), got


def test_the_listing_needs_the_token_like_every_other_route(tmp_path):
    app, api, srv = api_for(tmp_path)

    def ask():
        req = urllib.request.Request(
            f"http://127.0.0.1:{api.port}/v1/files")
        last = None
        for _ in range(50):
            try:
                urllib.request.urlopen(req, timeout=5)
                return 200
            except urllib.error.HTTPError as e:
                return e.code
            except urllib.error.URLError as e:
                last = e
                time.sleep(0.05)
        raise last

    async def go():
        await api.start()
        try:
            return await asyncio.to_thread(ask)
        finally:
            await api.stop()
            srv.stop()

    assert asyncio.run(go()) == 401
