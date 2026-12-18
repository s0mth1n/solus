"""An inspection opens the store so that it cannot write.

Recut of store-one-writer-and-readonly-inspections (main 12-19): the writer
lock in that branch is superseded by dirlock.claim, which is on main, so only
the read-only half is here. This is the piece that stops a report, a budget
check or an audit from being a second writer - and a second writable opener is
what costs the live agent its WAL.
"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from solus.store import Store

_HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_an_inspection_reads_the_facts(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "the gate code is 9182")
    st.close()
    ro = Store(str(tmp_path), read_only=True)
    try:
        assert ro.read_only is True
        assert ro.recall("9182"), "a read-only store cannot read the facts"
    finally:
        ro.close()


def test_an_inspection_cannot_write(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "a fact that stays put")
    st.close()
    ro = Store(str(tmp_path), read_only=True)
    try:
        try:
            ro.remember("fact", "an inspection must not write this")
            wrote = True
        except Exception:       # noqa: BLE001 - sqlite refuses the write
            wrote = False
        assert wrote is False, "a read-only store accepted a write"
        assert not ro.recall("must not write")
    finally:
        ro.close()


def test_an_inspection_creates_and_removes_nothing(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "a fact for the inspection")
    st.close()
    before = {n: (os.stat(os.path.join(str(tmp_path), n)).st_ino,
                  os.stat(os.path.join(str(tmp_path), n)).st_size,
                  round(os.stat(os.path.join(str(tmp_path), n)).st_mtime, 3))
              for n in sorted(os.listdir(str(tmp_path)))}
    ro = Store(str(tmp_path), read_only=True)
    ro.recall("inspection")
    ro.close()
    after = {n: (os.stat(os.path.join(str(tmp_path), n)).st_ino,
                 os.stat(os.path.join(str(tmp_path), n)).st_size,
                 round(os.stat(os.path.join(str(tmp_path), n)).st_mtime, 3))
             for n in sorted(os.listdir(str(tmp_path)))}
    assert after == before, (
        "the inspection changed the data dir: %s -> %s"
        % (sorted(before), sorted(after)))


def test_an_inspection_does_not_lock_out_the_agent(tmp_path):
    """The claim is exclusive for a writer and shared-or-nothing for a reader:
    an inspection must never be able to stop the live agent opening its own
    store."""
    holder = Store(str(tmp_path))
    try:
        ro = Store(str(tmp_path), read_only=True)   # degrades, does not refuse
        try:
            assert ro.read_only
        finally:
            ro.close()
        holder.remember("fact", "the agent still writes")
        assert holder.recall("still writes")
    finally:
        holder.close()


def test_an_inspection_of_a_store_held_by_another_process_is_allowed(tmp_path):
    data = str(tmp_path)
    holder = Store(data)
    try:
        holder.remember("fact", "the live store holds this")
        out = subprocess.run(
            [sys.executable, "-c",
             "import sys; sys.path.insert(0, %r)\n" % _HERE
             + "from solus.store import Store\n"
               "ro = Store(%r, read_only=True)\n" % data
             + "print('READ', bool(ro.recall('live store')))\n"
               "ro.close()\n"],
            capture_output=True, text=True, timeout=60,
            env=dict(os.environ, PYTHONPATH=_HERE))
        text = out.stdout + out.stderr
        assert "READ True" in text, text
    finally:
        holder.close()
