"""The app surface: a payload must not read as a claim it cannot support.

Three places where the absence of a failure read as a positive: the status
payload when the daemon's own contribution could not be asked, the files
listing when a folder could not be read, and a memory file that exists but
cannot be read, which looked exactly like an empty one.
"""
import json
import os
import stat

from stick import memfiles
from test_appapi import make, req, run


def test_status_says_when_it_is_partial(tmp_path):
    """Acceptance reads /v1/health to decide whether the box is healthy. A
    swallowed control-call failure returned ok: True with the daemon's
    contribution missing, which reads as "nothing more to report"."""
    def _boom(what):
        raise RuntimeError("control channel down")
    api, _ = make(tmp_path, on_control=_boom)

    async def go():
        await api.start()
        try:
            return await req(api, "GET", "/v1/health")
        finally:
            await api.stop()
    status, payload = run(go())
    assert status == 200
    body = json.loads(payload)
    assert body.get("partial") is True, body
    assert "control channel down" in body.get("status_error", ""), body


def test_a_healthy_status_is_not_marked_partial(tmp_path):
    api, _ = make(tmp_path, on_control=lambda what: {"wake": "on"})

    async def go():
        await api.start()
        try:
            return await req(api, "GET", "/v1/health")
        finally:
            await api.stop()
    status, payload = run(go())
    body = json.loads(payload)
    assert body["ok"] is True
    assert "partial" not in body
    assert body["wake"] == "on"


def test_the_files_listing_says_which_folder_it_could_not_read(tmp_path):
    api, _ = make(tmp_path)
    out = str(api.out_dir)
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "kept.txt"), "w") as f:
        f.write("x")
    os.chmod(out, 0o000)
    try:
        got = api.files_listing()
    finally:
        os.chmod(out, 0o755)
    assert got["complete"] is False, got
    assert any(u["where"] == "delivered" for u in got["unreadable"]), got
    # and the count is still the count of what was seen, not a claim of all
    assert got["count"] == 0


def test_a_listing_that_could_read_everything_is_complete(tmp_path,
                                                         monkeypatch):
    # HIS FOLDER IS ONE THE LISTING CAN LOOK IN (12-19). conftest pins the
    # workspace root under a regular file so no test can reach the live one;
    # listing Downloads there is ENOTDIR, which the listing honestly reports
    # as a place it could not read - so this test, which needs every place
    # readable, was asserting about the suite's own blocker. A folder that is
    # simply not there yet is the state a fresh box has.
    monkeypatch.setenv("STICK_WORKSPACE_ROOT", str(tmp_path / "his-folder"))
    api, _ = make(tmp_path)
    os.makedirs(str(api.out_dir), exist_ok=True)
    with open(os.path.join(str(api.out_dir), "kept.txt"), "w") as f:
        f.write("x")
    got = api.files_listing()
    assert got["complete"] is True, got
    assert got["unreadable"] == []
    assert got["count"] == 1


def test_a_downloads_folder_it_cannot_read_is_named(tmp_path, monkeypatch):
    """The other side of the test above: his Downloads folder exists and
    cannot be read, so the listing is not complete and says where."""
    ws = tmp_path / "his-folder"
    dl = ws / "Downloads"
    dl.mkdir(parents=True)
    (dl / "ticket.pdf").write_text("x")
    monkeypatch.setenv("STICK_WORKSPACE_ROOT", str(ws))
    api, _ = make(tmp_path)
    os.chmod(dl, 0o000)
    try:
        got = api.files_listing()
    finally:
        os.chmod(dl, 0o755)
    assert got["complete"] is False, got
    assert any(u["where"] == "download" for u in got["unreadable"]), got


def test_an_unreadable_memory_file_is_not_an_empty_one(tmp_path):
    d = str(tmp_path)
    p = memfiles.path_of(d, "memory")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        f.write("something")
    os.chmod(p, 0o000)
    try:
        got = memfiles.info(d, "memory")
    finally:
        os.chmod(p, 0o644)
    assert got["exists"] is True
    assert got["text"] == ""
    assert got["unreadable"], got


def test_an_empty_memory_file_is_quiet(tmp_path):
    d = str(tmp_path)
    p = memfiles.path_of(d, "memory")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").close()
    got = memfiles.info(d, "memory")
    assert got["exists"] is True
    assert got["text"] == ""
    assert got["unreadable"] == "", got
