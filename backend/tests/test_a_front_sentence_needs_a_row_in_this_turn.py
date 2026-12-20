"""The front's own sentences are checked against this turn's record.

Live 12-18: the front tool door answers a message by paraphrasing what a tool
just did - "I sent it to Ana", "saved to notes.txt", "I checked the page". The
worker path had a checker for that; the front's path had none, so a turn whose
tool call was refused could still tell him the work was done.

The record is the audit rows written for the message the turn answers
(actor='front', detail='msg=<id>'), the same rows _worker_acts reads for a
task. One checker, two records - not a second idea of what counts as a record.

What the front cannot back, it does not judge: a file claim needs the run's
file list, which this record does not carry, so file claims are left to the
delivery path that holds the payload.
"""
from types import SimpleNamespace

from solus import outgoing
from solus.agent import Solus
from solus.store import Store


def _app(tmp_path):
    store = Store(str(tmp_path))
    real = SimpleNamespace(store=store)
    return SimpleNamespace(
        store=store,
        cfg=SimpleNamespace(data_dir=str(tmp_path)),
        trace=lambda *a, **k: None,
        _delivering_result=False,
        _front_acts=lambda mid: Solus._front_acts(real, mid),
        _front_channels=lambda mid: Solus._front_channels(real, mid))


def _say(app, text, mid=41):
    return outgoing.apply(text, outgoing.Ctx(app=app, reply_to=mid,
                                             kind="text"))[0]


def test_a_send_this_turn_has_no_row_for_is_corrected(tmp_path):
    app = _app(tmp_path)
    out = _say(app, "I sent the file to Ana.")
    assert "sent the file" not in out, out
    assert "Nothing was sent" in out, out


def _would_be_dropped(text, kind):
    """The positive tests are only worth something if the sentence is a claim
    of that kind at all: an empty record must drop it."""
    from solus import verify
    _out, dropped, _e = verify.worker_result(text, acts=set(), files=(),
                                             only=(kind,))
    assert kind in dropped, (text, dropped)


def test_a_send_the_record_shows_is_left_alone(tmp_path):
    """The row a send writes for itself, not the tool's name (#289, 12-20):
    `mail_send` stopped backing a sentence because its own row is ok for an
    accepted-but-unconfirmed send."""
    app = _app(tmp_path)
    app.store.audit_add("front", "send_confirmed", "msg=41", ok=True)
    text = "I sent the file to Ana."
    _would_be_dropped(text, "send")
    assert _say(app, text) == text


def test_a_failed_tool_call_does_not_back_the_sentence(tmp_path):
    """A row written for a call that failed is not a record of the work."""
    app = _app(tmp_path)
    app.store.audit_add("front", "mail_send", "msg=41", ok=False)
    out = _say(app, "I sent the file to Ana.")
    assert "Nothing was sent" in out, out


def test_another_turns_rows_do_not_back_this_one(tmp_path):
    app = _app(tmp_path)
    app.store.audit_add("front", "send_confirmed", "msg=40", ok=True)
    out = _say(app, "I sent the file to Ana.", mid=41)
    assert "Nothing was sent" in out, out


def test_a_record_that_cannot_be_read_leaves_the_words_alone(tmp_path):
    """A broken lookup is not a verdict."""
    app = _app(tmp_path)

    def boom(mid):
        return set(), False
    app._front_acts = boom
    text = "I sent the file to Ana."
    assert _say(app, text) == text


def test_a_workers_result_is_not_checked_against_the_fronts_record(tmp_path):
    """The delivery path already checked a worker's words against the task's
    own rows; the front's record knows nothing about them."""
    app = _app(tmp_path)
    app._delivering_result = True
    text = "I saved the summary as summary.txt."
    assert _say(app, text) == text


class _Phone:
    """A phone whose answer is fixed, so the tool's outcome is the variable."""

    def __init__(self, out):
        self.out = out

    async def call(self, name, args, **kw):
        return self.out


def _tool_app(tmp_path, out):
    from test_core import make_app
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.phone = _Phone(out)
    app._current_msg_id = 1
    return app, srv


def _call(name):
    import json
    return {"function": {"name": name, "arguments": json.dumps({})}}


def test_the_tool_call_writes_the_row_the_guard_reads(tmp_path):
    """End to end: the front's tool call is what writes the row, keyed to the
    message the turn answers. Without this the guard reads an empty record and
    corrects a sentence that was true."""
    from test_core import run
    app, srv = _tool_app(tmp_path, "1: FrameLayout [0,0][1080,2400]")
    try:
        run(app._front_tool(_call("phone_tree")))
    finally:
        srv.stop()
    acts, recorded = app._front_acts(1)
    assert recorded, "the record could not be read"
    assert "phone_tree" in acts, acts


def test_a_failed_call_is_not_recorded_as_work(tmp_path):
    """A call that came back an error is a row, and not a record of the work."""
    from test_core import run
    app, srv = _tool_app(tmp_path, "error: the phone returned no screenshot")
    try:
        run(app._front_tool(_call("phone_screenshot")))
    finally:
        srv.stop()
    acts, recorded = app._front_acts(1)
    assert recorded
    assert "phone_screenshot" not in acts, acts


# --- the other half: a claim the record DOES back is not touched ------------
# Three kinds, three positive tests. Without these the file only proves the
# guard fires; it would pass with a guard that corrected every sentence.

def test_a_save_the_record_shows_is_left_alone(tmp_path):
    app = _app(tmp_path)
    app.store.audit_add("front", "remember", "msg=41 args", ok=True)
    text = "I saved that to your notes."
    _would_be_dropped(text, "store")
    assert _say(app, text) == text


def test_a_check_the_record_shows_is_left_alone(tmp_path):
    app = _app(tmp_path)
    app.store.audit_add("front", "read_file", "msg=41 args", ok=True)
    text = "I checked the file and it says 42."
    _would_be_dropped(text, "verify")
    assert _say(app, text) == text


def test_no_message_id_is_unsure_and_leaves_the_words_alone(tmp_path):
    """Not sure is not the same as absent: with no message to look the record
    up by, the guard has nothing to say and says nothing."""
    app = _app(tmp_path)
    text = "I sent the file to Ana."
    assert _say(app, text, mid=None) == text


# --- a caption rides on a file, so its file claim can be checked ------------

def test_a_caption_naming_the_file_it_carries_is_left_alone(tmp_path):
    app = _app(tmp_path)
    app.store.audit_add("front", "pdf", "msg=41", ok=True)
    text = "I've attached summary.txt."
    _would_be_dropped(text, "file")
    assert Solus._caption(app, text, 41, files=("/tmp/x/summary.txt",)) == text


def test_a_caption_naming_a_file_it_does_not_carry_is_corrected(tmp_path):
    """The file list is what makes the claim checkable: a caption that names
    notes.md while carrying summary.txt is the same wrong sentence a worker
    could write, and it goes out over the wrong attachment."""
    app = _app(tmp_path)
    app.store.audit_add("front", "pdf", "msg=41", ok=True)
    out = Solus._caption(app, "I've attached notes.md.", 41,
                         files=("/tmp/x/summary.txt",))
    assert "I've attached" not in out, out
    assert out.startswith("notes.md was not found"), out
