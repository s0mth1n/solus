"""A store line says which process and thread wrote it (12-21).

The app and a worker subprocess share data/log.jsonl. Two processes each
reporting once reads as one process reporting twice, and a fault inside the
worker cannot be told from the same fault inside the app. On 12-21 that
ambiguity cost a round on the rig and another on a reproduction: the store's
own orphan line could not say whether the app or the worker had lost the
files, and the answer had to be inferred from timing.

pid and thread are written unconditionally, not behind a probe flag.
"""
import json
import os
import subprocess
import sys
import threading

from stick.store import Store


def _lines(data_dir, event):
    path = os.path.join(str(data_dir), "log.jsonl")
    if not os.path.exists(path):
        return []
    out = []
    with open(path, encoding="utf-8") as fh:
        for ln in fh:
            try:
                rec = json.loads(ln)
            except ValueError:
                continue
            if rec.get("event") == event:
                out.append(rec)
    return out


def test_two_processes_are_told_apart_by_pid(tmp_path):
    """One line from this process and one from another, and they differ."""
    st = Store(str(tmp_path))
    st._log_line("probe_line", n=1)
    code = ("import sys; sys.path.insert(0, %r);"
            "from stick.store import Store;"
            "s = Store(%r, read_only=True);"
            "s._log_line('probe_line', n=2)"
            % (os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
               str(tmp_path)))
    r = subprocess.run([sys.executable, "-c", code], capture_output=True,
                       text=True)
    assert r.returncode == 0, r.stderr[-400:]
    got = _lines(tmp_path, "probe_line")
    assert len(got) == 2, got
    pids = [ln.get("pid") for ln in got]
    assert all(pids), (
        "a store line does not say which process wrote it, so two processes "
        "reporting once each read as one process reporting twice: " + str(got))
    assert len(set(pids)) == 2, pids
    assert os.getpid() in pids, pids
    st.close()


def test_the_thread_that_wrote_the_line_is_named(tmp_path):
    st = Store(str(tmp_path))

    def writer():
        st._log_line("probe_line", n=3)

    t = threading.Thread(target=writer, name="store-writer")
    t.start()
    t.join()
    got = _lines(tmp_path, "probe_line")
    assert got, "the line was not written at all"
    assert got[-1].get("thread") == "store-writer", got
    st.close()
