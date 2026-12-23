"""The Files page and the file link must agree about what exists.

12-17: the chat told him "It is in the app under Files" about a file that
was not on that page. A task's files are written under out/w<n>/ (or wherever
the worker put them) and the listing only read the top of out/, so the page
came back empty while /v1/file served the same file happily.
"""
import os
import tempfile

from test_core import make_app, run
from stick.appapi import AppAPI
from stick.store import Store


def _deliver(app, name, body=b"hello", sub="w1"):
    # outside the quiet window: a held line takes its file with it, and a
    # held file is not a delivered one
    app.cfg.quiet_start = 1
    app.cfg.quiet_end = 1
    tid = app.store.task_create("make a file", "write it")
    d = os.path.join(app.cfg.data_dir, "out", sub or f"w{tid}")
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, name)
    with open(p, "wb") as f:
        f.write(body)
    run(app._deliver({"task_id": tid, "ok": True, "text": "here", "files": [p]}))
    return p


def _api(app):
    return AppAPI(Store(app.cfg.data_dir), app.cfg.data_dir,
                  on_message=lambda i: None, token="t", port=0)


def test_a_delivered_file_in_a_worker_folder_is_listed():
    app, srv = make_app(tempfile.mkdtemp(), [])
    try:
        _deliver(app, "report.txt")
        api = _api(app)
        names = [f["name"] for f in api.files_listing()["files"]]
        assert "report.txt" in names, names
    finally:
        srv.stop()


def test_a_listed_file_is_one_the_link_can_open():
    app, srv = make_app(tempfile.mkdtemp(), [])
    try:
        _deliver(app, "report.txt")
        api = _api(app)
        entry = [f for f in api.files_listing()["files"]
                 if f["name"] == "report.txt"][0]
        assert entry["url"] == "/v1/file/report.txt"
        assert api._delivered_file("report.txt")
    finally:
        srv.stop()


def test_a_file_in_out_and_delivered_is_listed_once():
    app, srv = make_app(tempfile.mkdtemp(), [])
    try:
        p = _deliver(app, "once.txt", sub=None)
        top = os.path.join(app.cfg.data_dir, "out", "once.txt")
        os.makedirs(os.path.dirname(top), exist_ok=True)
        with open(top, "wb") as f:
            f.write(b"hello")
        api = _api(app)
        names = [f["name"] for f in api.files_listing()["files"]]
        assert names.count("once.txt") == 1, names
    finally:
        srv.stop()
