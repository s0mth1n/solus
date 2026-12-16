"""What happens to the files over time.

out/ was bounded and nothing else was: the inbox he sends into and the parts
of a split delivery were never cleaned, so on a five gigabyte box they are the
disk. Both are bounded now, and every file a sweep removes is written down by
name, because a line that told him "it's in your inbox" must not quietly stop
being true.
"""

import json
import os
import time

from solus import budget
from solus.store import Store

DAY = 86400


def box(tmp_path):
    store = Store(str(tmp_path))
    data = str(tmp_path)
    inbox = os.path.join(data, "inbox")
    split = os.path.join(data, "out", "split")
    os.makedirs(inbox, exist_ok=True)
    os.makedirs(split, exist_ok=True)
    return store, data, inbox, split


def put(d, name, size, age_d):
    p = os.path.join(d, name)
    with open(p, "wb") as f:
        f.write(b"x" * size)
    when = time.time() - age_d * DAY
    os.utime(p, (when, when))
    return p


def test_an_old_file_he_sent_is_cleaned_and_written_down(tmp_path):
    store, data, inbox, _split = box(tmp_path)
    old = put(inbox, "1700000000-old.pdf", 100, 40)
    fresh = put(inbox, "1700000000-new.pdf", 100, 1)
    now = time.time()
    res = budget._inbox(store, data, now, False)
    assert res == {"files": 1, "bytes": 100}, res
    assert not os.path.exists(old)
    assert os.path.exists(fresh)
    kept = json.loads(store.kv_get("files_cleaned", "[]"))
    assert [k["name"] for k in kept] == ["1700000000-old.pdf"], kept
    assert kept[0]["at"] == int(now)


def test_the_inbox_is_trimmed_to_its_size_oldest_first(tmp_path):
    store, data, inbox, _split = box(tmp_path)
    big = budget.INBOX_MAX_MB * 1024 * 1024
    oldest = put(inbox, "oldest.bin", big // 2 + 1, 2)
    newer = put(inbox, "newer.bin", big // 2 + 1, 1)
    res = budget._inbox(store, data, time.time(), False)
    assert res and res["files"] == 1, res
    assert not os.path.exists(oldest)
    assert os.path.exists(newer)


def test_parts_of_a_split_delivery_go_after_a_week(tmp_path):
    store, data, _inbox, split = box(tmp_path)
    old = put(split, "bundle.zip.part1of2", 10, 9)
    fresh = put(split, "bundle.zip.part2of2", 10, 1)
    other = put(split, "keep.txt", 10, 9)          # not a part: left alone
    res = budget._split(store, data, time.time(), False)
    assert res == {"files": 1, "bytes": 10}, res
    assert not os.path.exists(old)
    assert os.path.exists(fresh) and os.path.exists(other)


def test_a_dry_run_removes_nothing_and_records_nothing(tmp_path):
    store, data, inbox, _split = box(tmp_path)
    old = put(inbox, "1700000000-old.pdf", 100, 40)
    res = budget._inbox(store, data, time.time(), True)
    assert res == {"files": 1, "bytes": 100}, res
    assert os.path.exists(old)
    assert store.kv_get("files_cleaned", "[]") == "[]"


def test_nothing_is_removed_before_its_time(tmp_path):
    store, data, inbox, split = box(tmp_path)
    fresh = put(inbox, "1700000000-new.pdf", 100, 1)
    part = put(split, "bundle.zip.part1of2", 100, 1)
    assert budget._inbox(store, data, time.time(), False) == {}
    assert budget._split(store, data, time.time(), False) == {}
    assert os.path.exists(fresh) and os.path.exists(part)


def test_a_file_a_sweep_took_is_named_as_cleaned_not_lost(tmp_path):
    """The delivery line tells the difference between vanished and swept."""
    from test_core import make_app, run
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    gone = os.path.join(str(app.cfg.data_dir), "out", "old-report.pdf")
    app.store.kv_set("files_cleaned", json.dumps(
        [{"name": "old-report.pdf", "at": time.time() - 2 * DAY}]))
    try:
        run(app._deliver_files([gone], reply_to=1, title=""))
        lines = [b for k, b in app.tg.sent if k == "text"]
    finally:
        srv.stop()
    assert lines, "he was told nothing"
    assert "cleaned up on" in lines[0], lines[0]
    assert "old-report.pdf" in lines[0], lines[0]
    assert "isn't there any more" not in lines[0], lines[0]


def test_a_file_that_merely_vanished_still_says_that(tmp_path):
    from test_core import make_app, run
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    gone = os.path.join(str(app.cfg.data_dir), "out", "never-there.pdf")
    try:
        run(app._deliver_files([gone], reply_to=1, title=""))
        lines = [b for k, b in app.tg.sent if k == "text"]
    finally:
        srv.stop()
    assert lines and "isn't there any more" in lines[0], lines
    assert "cleaned up" not in lines[0], lines
