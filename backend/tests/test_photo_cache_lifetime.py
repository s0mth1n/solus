"""The photo cache's lifetime: caps, the clear hook, and a sentence when gone.

The row's two constraints, both from main 12-17:
  - pruning must never remove a photo a live conversation can still reference,
    because the path on the note has to resolve later or the tool answers a
    lie;
  - when a file is gone the tool says so in a sentence rather than an error.

And the exact case comes first rather than last: after a conversation is
cleared the model cannot be asked about its photos, so keeping them is the only
wrong answer.
"""
import os
import time

from stick import photocache
from stick.store import Store
from test_core import make_app, run


def mk(tmp_path):
    app, srv = make_app(str(tmp_path), {"front": [{"content": "x"}],
                                        "worker": [{"content": "x"}]})
    d = photocache.root(app.cfg.data_dir)
    os.makedirs(d, exist_ok=True)
    return app, srv, d


def photo(app, d, name, conversation="chat", mid=1, body="x"):
    p = os.path.join(d, name)
    with open(p, "w") as f:
        f.write(body)
    photocache.keep(app.store, app.cfg.data_dir, p, conversation, mid)
    return p


def test_a_cleared_conversation_takes_its_photos_with_it(tmp_path):
    """The exact case, first: after the clear nothing can be asked about the
    photo, so keeping it is the only wrong answer."""
    app, srv, d = mk(tmp_path)
    p = photo(app, d, "one.jpg")
    app.store.add_message("chat", "user", "look at this")
    assert os.path.exists(p)
    app.store.clear_session("chat")
    assert not os.path.exists(p), "the photo outlived the conversation"
    assert photocache.kept(app.store, p) is None
    srv.stop()


def test_an_archived_and_cleared_conversation_takes_its_photos_too(tmp_path):
    """The other clear path in the store: archive then clear, one
    transaction. A photo left behind by this one would be a leak the first
    path's test could not see."""
    app, srv, d = mk(tmp_path)
    p = photo(app, d, "two.jpg")
    app.store.add_message("chat", "user", "look at this")
    app.store.archive_and_clear("chat", key="k", title="t")
    assert not os.path.exists(p), "the photo outlived the archived chat"
    srv.stop()


def test_a_photo_a_live_conversation_can_reference_is_never_swept(tmp_path):
    """The constraint that makes this more than a delete: an old photo in a
    conversation that is still live stays, because the path on the note has
    to resolve later."""
    app, srv, d = mk(tmp_path)
    p = photo(app, d, "old.jpg")
    app.store.add_message("chat", "user", "look at this")
    # older than the age cap
    app.store.db.execute("UPDATE photo_cache SET added=? WHERE path=?",
                         (time.time() - (photocache.KEEP_DAYS + 1) * 86400, p))
    app.store.db.commit()
    got = photocache.sweep(app.store, app.cfg.data_dir)
    assert os.path.exists(p), "a referenced photo was swept for age"
    assert got["kept"] == 1
    srv.stop()


def test_the_age_cap_goes_once_the_conversation_is_gone(tmp_path):
    app, srv, d = mk(tmp_path)
    p = photo(app, d, "gone.jpg")
    app.store.add_message("chat", "user", "look at this")
    app.store.db.execute("UPDATE photo_cache SET added=? WHERE path=?",
                         (time.time() - (photocache.KEEP_DAYS + 1) * 86400, p))
    app.store.db.commit()
    # the conversation is cleared by the store, but the manifest is left as it
    # was on purpose: the sweep has to be able to answer this on its own
    app.store.db.execute("DELETE FROM messages WHERE session='chat'")
    app.store.db.commit()
    photocache.sweep(app.store, app.cfg.data_dir)
    assert not os.path.exists(p)
    srv.stop()


def test_the_count_cap_keeps_the_newest_and_says_how_many(tmp_path):
    app, srv, d = mk(tmp_path)
    app.store.add_message("chat", "user", "album")
    made = []
    for i in range(photocache.MAX_PER_CONVERSATION + 3):
        # a message id that is NOT in the conversation: these are the backlog
        # the caps are for, not photos a live message can still reference
        made.append(photo(app, d, "p%02d.jpg" % i, mid=9000 + i,
                          body="x" * (i + 1)))
        # one second apart, so "newest" is a fact rather than a tie
        app.store.db.execute("UPDATE photo_cache SET added=? WHERE path=?",
                             (time.time() + i, made[-1]))
        app.store.db.commit()
    got = photocache.sweep(app.store, app.cfg.data_dir)
    left = [r[0] for r in app.store.db.execute(
        "SELECT path FROM photo_cache ORDER BY added").fetchall()]
    assert len(left) == photocache.MAX_PER_CONVERSATION, (len(left), got)
    assert made[0] not in left and made[-1] in left, "the wrong end went"
    srv.stop()


def test_the_bytes_cap_is_a_ceiling_not_a_suggestion(tmp_path, monkeypatch):
    app, srv, d = mk(tmp_path)
    app.store.add_message("chat", "user", "album")
    monkeypatch.setattr(photocache, "MAX_BYTES_PER_CONVERSATION", 10)
    for i in range(3):
        photo(app, d, "b%d.jpg" % i, mid=9000 + i, body="x" * 6)
    photocache.sweep(app.store, app.cfg.data_dir)
    left = app.store.db.execute(
        "SELECT COALESCE(SUM(bytes),0) FROM photo_cache").fetchone()[0]
    assert int(left) <= 10, left
    srv.stop()


def test_a_file_the_manifest_does_not_know_is_not_ours_to_keep(tmp_path):
    """A photo written straight into the folder with no manifest row is the
    one thing the cache cannot answer for, so it does not pretend to: it goes
    rather than being kept forever by accident."""
    app, srv, d = mk(tmp_path)
    stray = os.path.join(d, "stray.jpg")
    with open(stray, "w") as f:
        f.write("x")
    photocache.sweep(app.store, app.cfg.data_dir)
    assert not os.path.exists(stray)
    srv.stop()


def test_a_missing_photo_is_a_sentence_that_names_it(tmp_path):
    line = photocache.missing_line("/data/photos/one.jpg")
    assert "one.jpg" in line
    assert "no longer have" in line
    assert "Error" not in line and "OSError" not in line and "[" not in line


def test_the_nightly_job_runs_the_sweep_and_records_a_line(tmp_path):
    """A cleaner with no line is a cleaner nobody can tell has run."""
    app, srv, d = mk(tmp_path)
    app.store.add_message("chat", "user", "x")
    stray = os.path.join(d, "stray.jpg")
    with open(stray, "w") as f:
        f.write("x")
    run(app._nightly_run({"id": 1, "name": "nightly", "text": "nightly"}))
    assert not os.path.exists(stray), "the nightly job did not sweep"
    assert app.store.kv_get("last_photo_sweep", ""), "no record of the sweep"
    srv.stop()
