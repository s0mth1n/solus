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
        _front_acts=lambda mid: Solus._front_acts(real, mid))


def _say(app, text, mid=41):
    return outgoing.apply(text, outgoing.Ctx(app=app, reply_to=mid,
                                             kind="text"))[0]


def test_a_send_this_turn_has_no_row_for_is_corrected(tmp_path):
    app = _app(tmp_path)
    out = _say(app, "I sent the file to Ana.")
    assert "sent the file" not in out, out
    assert "Nothing was sent" in out, out


def test_a_send_the_record_shows_is_left_alone(tmp_path):
    app = _app(tmp_path)
    app.store.audit_add("front", "mail_send", "msg=41", ok=True)
    text = "I sent the file to Ana."
    assert _say(app, text) == text


def test_a_failed_tool_call_does_not_back_the_sentence(tmp_path):
    """A row written for a call that failed is not a record of the work."""
    app = _app(tmp_path)
    app.store.audit_add("front", "mail_send", "msg=41", ok=False)
    out = _say(app, "I sent the file to Ana.")
    assert "Nothing was sent" in out, out


def test_another_turns_rows_do_not_back_this_one(tmp_path):
    app = _app(tmp_path)
    app.store.audit_add("front", "mail_send", "msg=40", ok=True)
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
