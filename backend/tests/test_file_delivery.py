"""File delivery: the name he reads, and every way a send can fail.

The row (12-16): a file the agent produces reaches him on Telegram as a
document with a sensible filename, the chat says what it is and what it is
not, and each failure path says what happened instead of going quiet -
too large for the channel, gone before the send, refused by the channel.

Rules kept: nothing outside the workspace is sent, no path leaks into a
spoken line, and one file per thing (never a zip he did not ask for).
"""

import asyncio
import os

import pytest

from stick.agent import (Stick, _attach_failed_line, _display_name,
                         _file_limits_note, _no_paths)
from test_core import make_app, run


def _unit_app():
    """The delivery method alone: no store, no model, no loop."""
    a = object.__new__(Stick)
    a.trace = lambda *a_, **k: None
    a._file_settle = 0
    sent = []

    async def say(text, reply_to=None, **kw):
        sent.append(text)
        return 1

    a._say = say
    return a, sent


class NameTG:
    """A client that takes the filename the way Telegram does."""

    chat_id = 1

    def __init__(self):
        self.docs = []          # (path, caption, name)
        self.photos = []
        self.texts = []

    async def send_document(self, path, caption="", name=None):
        self.docs.append((path, caption, name))
        return True

    async def send_photo(self, path, caption="", reply_to=None):
        self.photos.append(path)
        return True

    async def send_album(self, group, caption="", reply_to=None):
        return True

    async def send(self, text, reply_to=None, buttons=None):
        self.texts.append(text)
        return 1


def _capture_text(app):
    sent = []

    async def say(text, reply_to=None, **kw):
        sent.append(text)
        return 1

    app._say = say
    return sent


# ---------- 1. the name he reads ----------

def test_a_document_reaches_him_under_a_readable_name(tmp_path):
    """The worker wrote out/w12/report.pdf; he gets "Bose vs Sony.pdf"."""
    a, _sent = _unit_app()
    a.tg = tg = NameTG()
    out = tmp_path / "out" / "w12"
    out.mkdir(parents=True)
    p = out / "report.pdf"
    p.write_bytes(b"%PDF-1.4 tiny")
    run(a._deliver_files([str(p)], None, title="Bose vs Sony"))
    assert [d[2] for d in tg.docs] == ["Bose vs Sony.pdf"]
    # the caption names it too: a file message carries its own text
    assert tg.docs[0][1] == "Bose vs Sony.pdf"
    # and the artifact on disk is never renamed, so a read-back finds it
    assert tg.docs[0][0] == str(p)


@pytest.mark.parametrize("name,want", [
    ("overview.pdf", "overview.pdf"),        # already readable: kept
    ("pi-digits.csv", "pi-digits.csv"),
    ("output.pdf", "Pi digits.pdf"),         # a junk name takes the title
    ("8f3ac2d1.pdf", "Pi digits.pdf"),       # a hash
    ("notes (1).md", "notes (1).md"),        # his name, kept as it is
    ("untitled.pdf", "Pi digits.pdf"),
    ("tmp_7f3a.pdf", "Pi digits.pdf"),
    ("report.pdf", "Pi digits.pdf"),
    ("shot0.png", "shot0.png"),
])
def test_display_name(name, want):
    assert _display_name(name, "Pi digits PDF") == want


def test_a_junk_name_with_no_title_is_left_alone():
    """Never invent a name out of nothing: with no title the file keeps
    the name it has."""
    assert _display_name("output.pdf", "") == "output.pdf"
    assert _display_name("8f3ac2d1.pdf", "") == "8f3ac2d1.pdf"


def test_the_delivered_document_is_named_for_him(tmp_path):
    """End to end through _deliver: the caption he sees is the readable
    name, not the worker's scratch name."""
    app, srv = make_app(tmp_path, [])
    # quiet hours off: this asserts what arrives, and a run inside his quiet
    # window (23 to 7) holds a non-urgent task report instead of sending it.
    app.cfg.quiet_start = app.cfg.quiet_end = 0
    tid = app.store.task_create("Bose vs Sony", "compare them, send a pdf")
    d = os.path.join(app.cfg.data_dir, "out", f"w{tid}")
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, "output.pdf")
    with open(p, "wb") as fh:
        fh.write(b"%PDF-1.4 tiny")
    run(app._deliver({"task_id": tid, "ok": True,
                      "text": "The comparison is done and attached.",
                      "files": [p]}))
    srv.stop()
    assert app.tg.captions and app.tg.captions[-1] == "Bose vs Sony.pdf", \
        app.tg.captions
    assert [b for k, b in app.tg.sent if k == "doc"] == [p]


# ---------- 2. one file per thing, nothing moved ----------

def test_two_files_go_as_two_documents_and_never_a_zip(tmp_path):
    a, _sent = _unit_app()
    a.tg = tg = NameTG()
    paths = []
    for n in ("a.csv", "b.csv"):
        p = tmp_path / n
        p.write_text("x,y\n1,2\n")
        paths.append(str(p))
    run(a._deliver_files(paths, None, title="Prices"))
    assert len(tg.docs) == 2
    assert not any(d[0].lower().endswith(".zip") for d in tg.docs)
    assert all(os.path.exists(p) for p in paths)


# ---------- 3. failure: gone before the send ----------

def test_a_file_that_is_gone_is_not_called_still_downloading(tmp_path):
    """Missing and growing are different facts. A file that is not there
    used to be told as "still downloading", which was a claim about a file
    that did not exist."""
    a, sent = _unit_app()
    a.tg = tg = NameTG()
    gone = str(tmp_path / "out" / "w3" / "prices.pdf")
    run(a._deliver_files([gone], None, title="Prices"))
    assert tg.docs == []
    (msg,) = sent
    assert "isn't there any more" in msg
    assert "still downloading" not in msg
    assert str(tmp_path) not in msg          # no path leakage


def test_a_file_that_vanishes_mid_send_says_so(tmp_path):
    """Deleted between the size check and the open: a real race on a
    worker's scratch."""
    a, sent = _unit_app()

    class TG(NameTG):
        async def send_document(self, path, caption="", name=None):
            raise FileNotFoundError(2, "No such file or directory", path)

    a.tg = TG()
    p = tmp_path / "notes.txt"
    p.write_text("hi")
    run(a._deliver_files([str(p)], None, title="Notes"))
    (msg,) = sent
    assert "disappeared while I was sending it" in msg
    assert "isn't there any more" not in msg
    assert str(tmp_path) not in msg


def test_send_me_the_file_says_when_the_file_is_gone(tmp_path):
    """A resend that goes quiet leaves him with a stale "here it is"."""
    app, srv = make_app(tmp_path, [])
    pdf = tmp_path / "pi-digits.pdf"
    pdf.write_bytes(b"%PDF-1.4 tiny")
    tid = app.store.task_create("Compute 500 million digits of pi",
                                "compute 500 million digits of pi")
    app.store.task_finish(tid, "done", "done", [str(pdf)])
    pdf.unlink()
    sent = _capture_text(app)
    run(app.handle({"text": "send me the pi file from the 500 million "
                            "digit task", "message_id": 8}))
    srv.stop()
    assert any("isn't on my side any more" in t for t in sent), sent


# ---------- 4. failure: too large for the channel ----------

def test_an_oversized_file_says_the_size_and_the_cap(tmp_path):
    a, sent = _unit_app()
    a.tg = tg = NameTG()
    big = tmp_path / "pi.pdf"
    with open(big, "wb") as fh:
        fh.truncate(51 * 1024 * 1024)
    run(a._deliver_files([str(big)], None, title="Pi digits"))
    assert tg.docs == []                     # never counted as delivered
    # the first line names the file, its size and the cap; the second says
    # what to do about it. A stand-in with no data folder has nowhere to put
    # a part, so it gets the "ask for a smaller version" answer rather than
    # a split (12-16)
    msg = sent[0]
    assert "51MB" in msg and "50MB" in msg, msg
    assert "single file" in msg, msg
    assert any("smaller version" in m for m in sent), sent
    assert str(tmp_path) not in " ".join(sent)


# ---------- 5. failure: the channel refuses the send ----------

def test_a_refused_send_quotes_telegram_and_keeps_the_file(tmp_path):
    a, sent = _unit_app()

    class TG(NameTG):
        async def send_document(self, path, caption="", name=None):
            raise RuntimeError(
                "telegram sendDocument failed: {'ok': False, 'error_code': "
                "400, 'description': 'Bad Request: file must be non-empty'}")

    a.tg = TG()
    p = tmp_path / "out" / "w2" / "doc.pdf"
    p.parent.mkdir(parents=True)
    p.write_bytes(b"%PDF-1.4 tiny")
    run(a._deliver_files([str(p)], None, title="Contract"))
    (msg,) = sent
    assert "Telegram refused Contract.pdf" in msg
    assert "file must be non-empty" in msg
    assert "still have the file" in msg
    assert str(tmp_path) not in msg


def test_a_too_big_refusal_reads_as_the_size_problem():
    line = _attach_failed_line(
        "pi.pdf",
        RuntimeError("telegram sendDocument failed: {'error_code': 413, "
                     "'description': 'Request Entity Too Large'}"))
    assert "too big for Telegram" in line
    assert "smaller version" in line


def test_a_network_failure_does_not_read_as_a_channel_refusal():
    line = _attach_failed_line("pi.pdf", RuntimeError("connect timeout"))
    assert "didn't go out" in line
    assert "Telegram refused" not in line
    assert "network dropped" in line


def test_a_spoken_line_never_carries_a_path():
    assert _no_paths("saved /home/sandbox/stick/out/w3/report.pdf ok") == \
        "saved report.pdf ok"
    assert _no_paths("file:///tmp/a/b.pdf") == "b.pdf"
    # a URL is not a file path and must survive
    assert _no_paths("see https://example.com/a/b") == \
        "see https://example.com/a/b"


# ---------- 6. failure: a photo that never landed ----------

def test_a_photo_that_never_landed_is_not_counted_as_delivered(tmp_path):
    a, sent = _unit_app()

    class TG(NameTG):
        async def send_photo(self, path, caption="", reply_to=None):
            return False

    a.tg = TG()
    p = tmp_path / "shot.png"
    p.write_bytes(b"\x89PNG")
    out = run(a._deliver_files([str(p)], None, title="Screenshot"))
    assert out == []                         # not recorded as delivered
    (msg,) = sent
    assert "Couldn't attach shot.png" in msg
    assert "still have the file" in msg


def test_a_photo_client_that_says_nothing_is_not_treated_as_failed(tmp_path):
    """The app mirror and older clients return nothing at all: silence is
    not a failure, only an explicit False is."""
    a, sent = _unit_app()

    class TG(NameTG):
        async def send_photo(self, path, caption="", reply_to=None):
            return None

    a.tg = TG()
    p = tmp_path / "shot.png"
    p.write_bytes(b"\x89PNG")
    assert run(a._deliver_files([str(p)], None)) == [str(p)]
    assert sent == []


def test_an_album_the_channel_would_not_take_names_every_file(tmp_path):
    a, sent = _unit_app()

    class TG(NameTG):
        async def send_album(self, group, caption="", reply_to=None):
            return False

    a.tg = TG()
    paths = []
    for i in range(2):
        p = tmp_path / f"shot{i}.png"
        p.write_bytes(b"\x89PNG")
        paths.append(str(p))
    assert run(a._deliver_files(paths, None, title="Screens")) == []
    (msg,) = sent
    assert "Couldn't attach shot0.png, shot1.png" in msg


# ---------- 7. what it is not ----------

def test_the_file_limits_ride_along_in_the_chat_line(tmp_path):
    p = tmp_path / "summary.txt"
    p.write_text("Model list\n\nGroq LPU\n\nUnverified: Gemini 3.8 Flash - "
                 "not found in anything this job read.\n")
    note = _file_limits_note([str(p)], "Here is the summary.")
    assert note == "The file marks these as unverified: Gemini 3.8 Flash."


def test_a_line_that_already_says_unverified_is_not_repeated(tmp_path):
    p = tmp_path / "summary.txt"
    p.write_text("x\n\nUnverified: Gemini 3.8 Flash - nothing read it.\n")
    assert _file_limits_note([str(p)],
                            "Two names are unverified in the file.") == ""


def test_a_clean_file_gets_no_extra_sentence(tmp_path):
    p = tmp_path / "summary.txt"
    p.write_text("Model list\n\nGroq LPU\n")
    assert _file_limits_note([str(p)], "Here it is.") == ""


def test_a_delivered_file_states_what_is_not_backed(tmp_path):
    """The file carries the note at its end; he should not have to open it
    to learn that."""
    app, srv = make_app(tmp_path, [])
    # quiet hours off, as above: the note is asserted, not the hour it is sent.
    app.cfg.quiet_start = app.cfg.quiet_end = 0
    tid = app.store.task_create("model list file",
                                "make me a file listing the model names")
    d = os.path.join(app.cfg.data_dir, "out", f"w{tid}")
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, "summary.txt")
    with open(p, "w", encoding="utf-8") as fh:
        fh.write("Groq LPU\n\nUnverified: Gemini 3.8 Flash - not found in "
                 "anything this job read.\n")
    sent = _capture_text(app)
    run(app._deliver({"task_id": tid, "ok": True,
                      "text": "Here is the model list file.",
                      "files": [p]}))
    srv.stop()
    assert any("unverified: gemini 3.8 flash" in t.lower() for t in sent), sent


# ---------- 8. the worker subprocess keeps the name ----------

def test_a_worker_document_keeps_its_name_across_the_pipe(tmp_path):
    a = object.__new__(Stick)
    a.trace = lambda *x, **k: None
    got = []

    class TG:
        async def send_document(self, path, caption="", name=None):
            got.append((path, caption, name))

    a.tg = TG()
    run(a._relay_worker_event(1, {"kind": "doc", "path": "/tmp/x/output.pdf",
                                  "caption": "Bose vs Sony.pdf",
                                  "name": "Bose vs Sony.pdf"}))
    assert got == [("/tmp/x/output.pdf", "Bose vs Sony.pdf",
                    "Bose vs Sony.pdf")]


def test_the_worker_process_emits_the_name(capsys):
    from stick.workerd import LineTG
    run(LineTG().send_document("/tmp/x/output.pdf", caption="Bose.pdf",
                               name="Bose vs Sony.pdf"))
    import json
    line = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert line["kind"] == "doc"
    assert line["name"] == "Bose vs Sony.pdf"


# ---------- the wrong party named (inventory row 10, 12-17) ----------

def test_our_own_size_error_does_not_blame_telegram():
    """_TOO_BIG was searched over any exception's text, so an error of ours
    whose wording contains "too big" told him Telegram refused the file."""
    line = _attach_failed_line(
        "pi.pdf", RuntimeError("file too big for one message: 9 MB"))
    assert "Telegram" not in line, line
    assert "didn't go out" in line
    assert "still have the file" in line


def test_a_send_that_did_not_land_names_no_party_it_did_not_hear_from():
    """send_photo and send_album return False both when the channel refused
    and when there was no channel at all, so "Telegram wouldn't take it" was
    an attribution the return value never carried."""
    from stick.agent import _attach_not_sent

    class NoChannel:
        chat_id = None

    class Channel:
        chat_id = 42

    one = _attach_not_sent("a.jpg", NoChannel(), one=True)
    assert "no channel is connected" in one and "Telegram" not in one
    two = _attach_not_sent("a.jpg, b.jpg", Channel())
    assert "the send did not go through" in two and "Telegram" not in two


def test_a_photo_the_client_would_not_take_does_not_blame_it(tmp_path):
    a, sent = _unit_app()

    class TG(NameTG):
        chat_id = None

        async def send_photo(self, path, caption="", reply_to=None):
            return False

    a.tg = TG()
    p = tmp_path / "out" / "w3" / "pic.jpg"
    p.parent.mkdir(parents=True)
    p.write_bytes(b"\xff\xd8\xff tiny jpeg")
    run(a._deliver_files([str(p)], None, title="Pic"))
    (msg,) = sent
    assert "Telegram" not in msg, msg
    assert "no channel is connected" in msg
    assert "didn't go out" in msg


def test_a_mention_of_telegram_is_not_evidence_that_it_refused():
    """The messenger's answer is a response we can point at - an error_code,
    a description, or the API host. A wording that merely says "telegram"
    and "failed" is a text guess, and it named the wrong party."""
    ours = _attach_failed_line(
        "pi.pdf", RuntimeError("telegram sendDocument failed: connect timeout"))
    assert "Telegram refused" not in ours, ours
    assert "didn't go out" in ours
    # and a real answer still reads as one
    theirs = _attach_failed_line(
        "pi.pdf", RuntimeError(
            "telegram sendDocument failed: {'ok': False, 'error_code': 400, "
            "'description': 'Bad Request: file must be non-empty'}"))
    assert "Telegram refused pi.pdf: file must be non-empty." in theirs
