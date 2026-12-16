"""Row 68: one writer at a time in the skills tree.

Two imports of the same pack, or a use count landing beside a disable,
used to interleave: both read the tree before either wrote it, both
wrote, and the loser still told him it had saved something. The lock is
the row's own gap ("no lock" in the parts that make a hub safe), and the
refusal has to say which pack is already being written rather than
overwriting it.
"""
import threading
import time

import pytest

from solus import curator, skillimport
from test_appapi import run
from test_skill_import import GOOD, OK, fake


def test_two_imports_of_the_same_pack_do_not_interleave(tmp_path):
    d = str(tmp_path)
    res, snd = fake(OK)
    inside = threading.Event()
    other_done = threading.Event()
    real_write = curator._write_now
    out = {}

    def slow_write(path, text):
        # called inside the lock, so the other import is now in its window
        inside.set()
        other_done.wait(5)
        real_write(path, text)

    def first():
        curator._write_now = slow_write
        try:
            out["first"] = run(skillimport.import_skill(
                d, "https://h.example/s.md", "", res, snd))
        except curator.CuratorError as e:
            out["first"] = e
        finally:
            curator._write_now = real_write

    def second():
        inside.wait(5)
        try:
            out["second"] = run(skillimport.import_skill(
                d, "https://h.example/s.md", "", res, snd))
        except curator.CuratorError as e:
            out["second"] = e
        other_done.set()

    threads = [threading.Thread(target=first), threading.Thread(target=second)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)

    assert isinstance(out["first"], dict), out
    assert out["first"]["state"] == "draft"
    # the loser is told, and told which pack - not handed a second "draft ready"
    assert isinstance(out["second"], curator.CuratorError), out["second"]
    assert out["second"].status == 409
    assert "pdf-fill" in str(out["second"]), str(out["second"])
    assert "being written" in str(out["second"]), str(out["second"])
    # and there is exactly one draft on disk, whole
    assert curator._names(curator.drafts_dir(d)) == ["pdf-fill"]
    assert curator.get(d, "pdf-fill")["state"] == "draft"


def test_a_second_thread_is_refused_and_the_lock_is_free_afterwards(tmp_path):
    d = str(tmp_path)
    seen = {}

    def holder():
        with curator.writing(d, "the skill pdf-fill"):
            time.sleep(2.0)          # longer than LOCK_WAIT

    t = threading.Thread(target=holder)
    t.start()
    time.sleep(0.2)
    with pytest.raises(curator.CuratorError) as e:
        with curator.writing(d, "the skill other"):
            pass
    seen["msg"] = str(e.value)
    t.join(10)
    assert "pdf-fill" in seen["msg"], seen
    assert "nothing was changed" in seen["msg"], seen
    # the refusal closed its own descriptor: the next write goes through
    assert curator.create(d, "still-writable", "a skill", "1. do it")


def test_a_nested_write_does_not_deadlock(tmp_path):
    """create() takes the lock and so does the _write() it calls."""
    d = str(tmp_path)
    assert curator.create(d, "nested-ok", "a skill", "1. do it")["state"] \
        == "approved"
    assert curator.edit(d, "nested-ok", body="1. do it twice")["state"] \
        == "approved"


def test_concurrent_use_counts_all_land(tmp_path):
    """meta.json is a read-modify-write: two reads both incremented from
    the same number and one count vanished."""
    d = str(tmp_path)
    curator.create(d, "pdf-fill", "Fill a PDF form", "1. open the form")
    real = curator._meta_save
    gate = threading.Event()

    def slow_save(data_dir, m):
        if not gate.is_set():
            gate.set()
            time.sleep(0.4)      # the other thread reads meta in this window
        real(data_dir, m)

    curator._meta_save = slow_save
    try:
        threads = [threading.Thread(target=curator.record_use,
                                    args=(d, "pdf-fill")) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(20)
    finally:
        curator._meta_save = real
    assert curator._meta(d)["pdf-fill"]["uses"] == 2


def test_a_disable_is_never_silently_undone_by_a_use(tmp_path):
    """The other half of the same read-modify-write: a use count landing
    beside a disable wrote the old meta back and re-enabled the skill."""
    d = str(tmp_path)
    curator.create(d, "pdf-fill", "Fill a PDF form", "1. open the form")
    real = curator._meta_save
    gate = threading.Event()
    outcome = {}

    def slow_save(data_dir, m):
        if not gate.is_set():
            gate.set()
            time.sleep(0.4)
        real(data_dir, m)

    def disable():
        try:
            outcome["off"] = curator.set_enabled(d, "pdf-fill", False)
        except curator.CuratorError as e:
            outcome["off"] = e

    curator._meta_save = slow_save
    try:
        t = threading.Thread(target=curator.record_use, args=(d, "pdf-fill"))
        t.start()
        gate.wait(5)
        off = threading.Thread(target=disable)
        off.start()
        t.join(20)
        off.join(20)
    finally:
        curator._meta_save = real
    # it landed or it refused by name; either way the skill is off, never
    # quietly back on
    assert isinstance(outcome["off"], dict) or \
        "pdf-fill" in str(outcome["off"]), outcome
    assert curator.is_disabled(d, "pdf-fill"), curator._meta(d)
