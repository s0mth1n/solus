"""Going back to a copy, from chat.

The doctor named the newest copy and the ctl could check one, but from chat
there was no way to see what copies exist or to pick one, so a copy he had was
a line in a report he could not act on.

F of the no-commands plan (12-21) took /backups and /restore off the chat
path. The listing has a plain door - his_things(kind="backups"), part B - so
those tests drive a real turn with the scripted model. Restoring has none in
these tests' shape: part C's plain door is a card that acts only at the tap,
and what is pinned here is the naming, the refusal and the safety copy the
handler produces, so those call the kept handler directly.
"""
import os
import sqlite3
import time

from solus import migrations
from test_core import make_app, run, tool_text, tool_texts


def said(app):
    return [b for k, b in app.tg.sent if k == "text"]


def take_copy(app, tag="tasks.ack_sent", age_days=0):
    """A real copy of the live database, named the way a migration names it."""
    data = str(app.cfg.data_dir)
    path = migrations.backup(os.path.join(data, "solus.db"), data, tag)
    if age_days:
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(
            time.time() - age_days * 86400))
        new = os.path.join(os.path.dirname(path),
                           f"pre-migration-{tag}-{stamp}.db")
        os.rename(path, new)
        path = new
    return path


def test_backups_lists_what_he_can_go_back_to(tmp_path):
    app, srv = make_app(tmp_path, {"front": [
        {"tool_calls": [("his_things", {"kind": "backups"})]},
        {"content": "ok"}], "worker": []})
    try:
        app.store.remember("fact", "the invoice was paid on the 14th")
        copy = take_copy(app)
        run(app.handle({"text": "what backups do I have?", "message_id": 1}))
        text = tool_text(srv)
    finally:
        srv.stop()
    assert os.path.basename(copy) in text, text
    assert "before a migration" in text, text
    assert "opens" in text, text
    assert "1 facts" in text, text
    assert "Say which one to put back" in text, text


def test_a_copy_that_will_not_open_is_listed_and_not_offered(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    try:
        copy = take_copy(app)
        size = os.path.getsize(copy)
        with open(copy, "r+b") as f:      # a real, unopenable copy
            f.truncate(size // 2)
        run(app._command("/backups", {"message_id": 1}))
        listing = said(app)[-1]
        run(app._command(f"/restore {os.path.basename(copy)}",
                         {"message_id": 2}))
        refused = said(app)[-1]
    finally:
        srv.stop()
    assert os.path.basename(copy) in listing, listing
    assert "does not restore" in listing, listing
    assert "can't restore" in refused, refused


def test_restore_needs_the_name_and_says_what_it_replaces(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    try:
        app.store.remember("fact", "the invoice was paid on the 14th")
        copy = take_copy(app)
        run(app._command("/restore", {"message_id": 1}))
        asked = said(app)[-1]
        rows = [r["text"] for r in app.store.db.execute(
            "SELECT text FROM memory").fetchall()]
    finally:
        srv.stop()
    assert "Name the one you want" in asked, asked
    assert os.path.basename(copy) in asked, asked
    assert "everything written since it was taken" in asked, asked
    # a bare /restore restored nothing: the fact is still the live one
    assert "the invoice was paid on the 14th" in rows, rows


def test_restoring_a_named_copy_brings_it_back_and_keeps_a_way_out(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    try:
        app.store.remember("fact", "the invoice was paid on the 14th")
        copy = take_copy(app)
        app.store.remember("fact", "written after the copy")
        run(app._command(f"/restore {os.path.basename(copy)}",
                         {"message_id": 1}))
        text = said(app)[-1]
        rows = [r["text"] for r in app.store.db.execute(
            "SELECT text FROM memory").fetchall()]
        safety = [f for f in os.listdir(str(app.cfg.data_dir) + "/backups")
                  if f.startswith("pre-migration-before-restore-")]
    finally:
        srv.stop()
    assert "Restored" in text, text
    assert "the invoice was paid on the 14th" in rows, rows
    assert "written after the copy" not in rows, rows   # it is gone, as asked
    assert safety, "the state before the restore is kept"
    assert safety[0] in text, text


def _copies(app, n, tag="tasks.ack_sent"):
    made = []
    for i in range(n):
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(
            time.time() - i * 3600))
        data = str(app.cfg.data_dir)
        path = migrations.backup(os.path.join(data, "solus.db"), data,
                                 f"{tag}{i}")
        new = os.path.join(os.path.dirname(path),
                           f"pre-migration-{tag}{i}-{stamp}.db")
        os.rename(path, new)
        made.append(new)
    return made


def test_twelve_copies_are_all_listed_and_the_older_ones_say_why(
        tmp_path):
    """A copy he cannot see is a copy he cannot pick: every one is named,
    and the ones beyond the first five say they were not checked here."""
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    try:
        copies = _copies(app, 12)
        # The plain door's own function, called as the front turn calls it.
        # Not through app.handle: the egress scrubber replaces any string that
        # passes a card-number check, and one of these twelve stamps is
        # Luhn-valid, so the model's copy of the listing says "[redacted]"
        # where that copy's name was. That is the scrubber's business (its own
        # tests own it); what this test pins is that the listing names every
        # copy, so it reads the listing before that layer.
        from solus import tools as _tools
        text = run(_tools.his_things("backups", app=app))
    finally:
        srv.stop()
    for path in copies:
        assert os.path.basename(path) in text, (os.path.basename(path), text)
    assert "not checked here" in text, text
    assert "a restore checks it before it changes anything" in text, text


def test_more_than_twelve_says_how_many_older_and_how_far_back(tmp_path):
    app, srv = make_app(tmp_path, {"front": [
        {"tool_calls": [("his_things", {"kind": "backups"})]},
        {"content": "ok"},
        {"tool_calls": [("his_things", {"kind": "backups",
                                       "words": "all"})]},
        {"content": "ok"}], "worker": []})
    try:
        _copies(app, 14)
        run(app.handle({"text": "what backups do I have?", "message_id": 1}))
        short = tool_texts(srv)[0]
        run(app.handle({"text": "show me all the backups", "message_id": 2}))
        full = tool_texts(srv)[1]
    finally:
        srv.stop()
    assert "And 2 older" in short, short
    assert "ask for all the backups" in short, short
    assert len(full.splitlines()) > len(short.splitlines()), (short, full)


def test_a_date_that_picks_one_copy_is_enough_and_two_is_a_question(
        tmp_path):
    """A date or the start of a name works when it picks exactly one; when it
    picks several he is shown them instead of a guess."""
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    try:
        app.store.remember("fact", "the invoice was paid on the 14th")
        copies = _copies(app, 3)          # same tag prefix, different stamps
        stamp = os.path.basename(copies[0]).split("-")[-1][:8]
        run(app._command(f"/restore {stamp}", {"message_id": 1}))
        by_date = said(app)[-1]
        run(app._command("/restore pre-migration-tasks", {"message_id": 2}))
        ambiguous = said(app)[-1]
    finally:
        srv.stop()
    assert "Restored" in by_date, by_date
    assert "picks 3 copies" in ambiguous, ambiguous
    assert "Restored" not in ambiguous, ambiguous
