"""Surveys 12+15: backups verify and go off-host, a damaged database
restores itself from the newest good snapshot."""
import asyncio
import json
import os
import sqlite3
import time

from stick import doctor
from stick.store import Store
from test_core import FakeTG


def run(c):
    return asyncio.run(c)


def _agent(store, tmp_path, tg=None):
    from types import SimpleNamespace
    from stick.agent import Stick
    a = object.__new__(Stick)
    a.store = store
    a.cfg = SimpleNamespace(data_dir=str(tmp_path))
    a.trace = lambda *x, **k: None
    if tg is not None:
        a.tg = tg
    return a


def _snapshot(store, tmp_path, stamp):
    """A real snapshot of the live store, named like the weekly job's."""
    bdir = tmp_path / "backups"
    bdir.mkdir(exist_ok=True)
    dst = str(bdir / f"solus-{stamp}.db")
    out = sqlite3.connect(dst)
    store.db.backup(out)
    out.close()
    return dst


def _wedge(tmp_path):
    """Leave a file sqlite cannot read where solus.db lives."""
    for suf in ("-wal", "-shm"):
        p = tmp_path / f"solus.db{suf}"
        if p.exists():
            p.unlink()
    with open(tmp_path / "solus.db", "wb") as f:
        f.write(b"this is not sqlite at all" * 100)


def test_backup_snapshot_goes_to_the_owner_off_host(tmp_path):
    """Survey 12.1: each weekly snapshot reaches the owner as a document
    with its date, size and snapshot count; rotation still trims to 4."""
    st = Store(str(tmp_path))
    st.remember("fact", "backup me")
    tg = FakeTG()
    a = _agent(st, tmp_path, tg)
    run(a._backup_run({"name": "weekly_backup"}))
    docs = [p for k, p in tg.sent if k == "doc"]
    assert len(docs) == 1
    assert os.path.basename(docs[0]).startswith("solus-")
    # rotation still trims to 4 with the off-host copy in place
    for _ in range(4):
        time.sleep(1.1)
        run(a._backup_run({"name": "weekly_backup"}))
    d = tmp_path / "backups"
    assert len(list(d.glob("solus-*.db"))) == 4
    assert len([p for k, p in tg.sent if k == "doc"]) == 5


def test_backup_failing_integrity_is_deleted_and_announced(tmp_path, monkeypatch):
    """Survey 12.2: a snapshot that fails its integrity check is no
    backup - it is deleted and the owner hears it plainly."""
    import stick.agent as agent_mod
    st = Store(str(tmp_path))
    tg = FakeTG()
    a = _agent(st, tmp_path, tg)
    # the check RAN and said no: (failed, and no reason it could not run)
    monkeypatch.setattr(agent_mod, "_integrity_verdict",
                        lambda p: (False, ""))
    run(a._backup_run({"name": "weekly_backup"}))
    assert list((tmp_path / "backups").glob("solus-*.db")) == []
    said = [b for k, b in tg.sent if k == "text"]
    assert any("integrity check" in t for t in said)
    # AND IT SAYS FAILED, NOT COULD NOT RUN (gate, 12-17): with only "integrity
    # check" asserted, a regression that deleted the file while telling him the
    # check could not run passed both this test and the kept one.
    assert any("failed its integrity check" in t for t in said), said
    assert not any("could not run" in t for t in said), said


def test_integrity_check_helper_reads_real_files(tmp_path):
    """The check itself: a real snapshot passes, a garbage file fails."""
    from stick.agent import _integrity_ok
    st = Store(str(tmp_path))
    st.remember("fact", "x")
    good = _snapshot(st, tmp_path, "20261201-030000")
    assert _integrity_ok(good) is True
    bad = str(tmp_path / "backups" / "solus-20261202-030000.db")
    with open(bad, "wb") as f:
        f.write(b"garbage" * 100)
    assert _integrity_ok(bad) is False


def test_doctor_warns_without_a_recent_backup(tmp_path):
    """Survey 12.3: no snapshot, or none in 8 days, is a doctor warn;
    a fresh one is ok."""
    from test_core import make_app
    app, srv = make_app(tmp_path, [])
    try:
        assert "backup" in {c["id"] for c in doctor.doctor(app)["checks"]
                            if c["level"] == "warn"}
        bdir = tmp_path / "backups"
        bdir.mkdir()
        old = time.strftime("%Y%m%d-%H%M%S", time.localtime(
            time.time() - 9 * 86400))
        (bdir / f"solus-{old}.db").write_bytes(b"x")
        assert "backup" in {c["id"] for c in doctor.doctor(app)["checks"]
                            if c["level"] == "warn"}
        fresh = time.strftime("%Y%m%d-%H%M%S")
        (bdir / f"solus-{fresh}.db").write_bytes(b"x")
        assert "backup" in {c["id"] for c in doctor.doctor(app)["checks"]
                            if c["level"] == "ok"}
    finally:
        srv.stop()


def test_corrupt_db_restores_the_newest_snapshot(tmp_path):
    """Survey 15.1: a damaged database is set aside and the newest
    snapshot comes back with its facts, no clean start."""
    st = Store(str(tmp_path))
    st.remember("fact", "the good fact")
    _snapshot(st, tmp_path, "20261201-030000")
    _wedge(tmp_path)
    st2 = Store(str(tmp_path))
    assert st2.recovered_from is not None
    assert ".corrupt-" in st2.recovered_from
    assert st2.restored_backup == "solus-20261201-030000.db"
    rows = st2.db.execute("SELECT text FROM memory").fetchall()
    assert any(r["text"] == "the good fact" for r in rows)
    assert os.path.exists(st2.recovered_from)   # aside kept


def test_corrupt_db_with_no_snapshots_starts_clean(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "doomed")
    _wedge(tmp_path)
    st2 = Store(str(tmp_path))
    assert st2.recovered_from is not None
    assert st2.restored_backup is None
    assert st2.db.execute("SELECT count(*) c FROM memory"
                          ).fetchone()["c"] == 0


def test_bad_snapshots_are_skipped_for_a_good_older_one(tmp_path):
    """Two bad snapshots, then a good one: the good one wins."""
    st = Store(str(tmp_path))
    st.remember("fact", "the good fact")
    _snapshot(st, tmp_path, "20261201-030000")
    bdir = tmp_path / "backups"
    (bdir / "solus-20261202-030000.db").write_bytes(b"garbage" * 50)
    (bdir / "solus-20261203-030000.db").write_bytes(b"garbage" * 50)
    _wedge(tmp_path)
    st2 = Store(str(tmp_path))
    assert st2.restored_backup == "solus-20261201-030000.db"
    rows = st2.db.execute("SELECT text FROM memory").fetchall()
    assert any(r["text"] == "the good fact" for r in rows)


def test_four_bad_snapshots_mean_a_clean_start(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "doomed")
    good = _snapshot(st, tmp_path, "20261201-030000")
    bdir = tmp_path / "backups"
    # four newer bad snapshots: the good fifth is beyond the max of 4
    for d in range(2, 6):
        (bdir / f"solus-2026120{d}-030000.db").write_bytes(b"garbage" * 50)
    _wedge(tmp_path)
    st2 = Store(str(tmp_path))
    assert st2.restored_backup is None
    assert st2.db.execute("SELECT count(*) c FROM memory"
                          ).fetchone()["c"] == 0


def test_boot_tells_the_owner_which_backup_came_back(tmp_path):
    """One plain boot line names the backup date and the kept aside."""
    from test_core import make_app
    app, srv = make_app(tmp_path, [])
    app.store.remember("fact", "the good fact")
    _snapshot(app.store, tmp_path, "20261201-030000")
    app.store.db.close()
    srv.stop()
    _wedge(tmp_path)
    app2, srv2 = make_app(tmp_path, [])
    try:
        assert app2.store.restored_backup == "solus-20261201-030000.db"
        run(app2._boot_recovery())
        said = [b for k, b in app2.tg.sent if k == "text"]
        # THE PATH IS THE LOG'S, NOT HIS (main 12-18): he is told which
        # backup came back and that what was damaged is still there; the
        # filesystem path lives in store_corruption_set_aside in log.jsonl.
        assert any("20261201-030000" in t and "still on the box" in t
                   for t in said), said
        assert not any(".corrupt-" in t for t in said), (
            "his line carries a filesystem path: %r" % (said,))
    finally:
        srv2.stop()


def test_a_corrupt_db_restores_from_a_copy_taken_before_a_migration(
        tmp_path):
    """A data migration's own pre-flight copy is a restore point, and
    restoring it has to work: the schema under it is older than this build,
    so the app has to bring it forward and his facts have to come back."""
    from stick import migrations
    st = Store(str(tmp_path))
    st.remember("fact", "the good fact")
    st.close()
    pre = migrations.backup(os.path.join(str(tmp_path), "solus.db"),
                            str(tmp_path), "tasks.ack_sent")
    assert pre and os.path.exists(pre)
    con = sqlite3.connect(pre)          # the schema moved on under the copy
    try:
        con.execute(f"PRAGMA user_version={migrations.CURRENT - 1}")
        con.commit()
    finally:
        con.close()
    _wedge(tmp_path)
    st2 = Store(str(tmp_path))
    try:
        assert st2.recovered_from is not None
        assert st2.restored_backup == os.path.basename(pre)
        assert migrations.version(st2.db) == migrations.CURRENT
        rows = st2.db.execute("SELECT text FROM memory").fetchall()
        assert any(r["text"] == "the good fact" for r in rows), rows
        st2.remember("fact", "still writable")
    finally:
        st2.close()


def test_a_broken_copy_from_before_a_migration_is_not_offered(tmp_path):
    """Listed but not offered: a copy that will not open is skipped, and the
    boot is the clean start it would have been without it."""
    from stick import migrations
    st = Store(str(tmp_path))
    st.remember("fact", "doomed")
    st.close()
    pre = migrations.backup(os.path.join(str(tmp_path), "solus.db"),
                            str(tmp_path), "tasks.ack_sent")
    size = os.path.getsize(pre)
    with open(pre, "r+b") as f:
        f.truncate(size // 2)
    _wedge(tmp_path)
    st2 = Store(str(tmp_path))
    try:
        assert st2.restored_backup is None
        assert st2.db.execute("SELECT count(*) c FROM memory"
                              ).fetchone()["c"] == 0
    finally:
        st2.close()


def test_the_doctor_counts_a_copy_taken_before_a_migration(tmp_path):
    from test_core import make_app
    app, srv = make_app(tmp_path, [])
    try:
        bdir = tmp_path / "backups"
        bdir.mkdir(exist_ok=True)
        (bdir / "pre-migration-tasks.ack_sent-20261216-120000.db"
         ).write_bytes(b"x")
        checks = {c["id"]: c for c in doctor.doctor(app)["checks"]}
    finally:
        srv.stop()
    b = checks["backup"]
    assert b["level"] == "ok", b
    assert "pre-migration copy" in b["message"], b
    assert "tasks.ack_sent" in b["message"], b


def test_the_doctor_warns_when_the_newest_copy_is_old(tmp_path):
    from test_core import make_app
    app, srv = make_app(tmp_path, [])
    try:
        bdir = tmp_path / "backups"
        bdir.mkdir(exist_ok=True)
        (bdir / "pre-migration-tasks.ack_sent-20261201-120000.db"
         ).write_bytes(b"x")
        checks = {c["id"]: c for c in doctor.doctor(app)["checks"]}
    finally:
        srv.stop()
    b = checks["backup"]
    assert b["level"] == "warn", b
    assert "No recent restore point" in b["message"], b
    assert "pre-migration copy" in b["message"], b


def test_a_snapshot_it_could_not_check_is_kept_and_says_so(tmp_path,
                                                          monkeypatch):
    """A snapshot sqlite could not open has not failed the check, it has not
    had one (main 12-17). Deleting it throws away the one copy taken while the
    store was readable, and "failed its integrity check" is a claim nothing
    established."""
    import stick.agent as agent_mod
    st = Store(str(tmp_path))
    tg = FakeTG()
    a = _agent(st, tmp_path, tg)
    monkeypatch.setattr(agent_mod, "_integrity_verdict",
                        lambda p: (False, "unable to open database file"))
    run(a._backup_run({"name": "weekly_backup"}))
    kept = list((tmp_path / "backups").glob("solus-*.db"))
    assert len(kept) == 1, kept                  # kept, not deleted
    said = [b for k, b in tg.sent if k == "text"]
    assert any("could not run the integrity check" in t for t in said), said
    assert any("kept the file" in t for t in said), said
    assert not any("failed its integrity check" in t for t in said), said
    # and an unverified snapshot is not the one he is sent off the phone
    assert [p for k, p in tg.sent if k == "doc"] == [], tg.sent


def test_the_verdict_tells_a_bad_snapshot_from_one_it_could_not_open(tmp_path):
    """The three states, on real files: a good snapshot, a file that opens and
    is not a database (the check ran and said no), and a file this process
    cannot open at all (no check happened)."""
    from stick.agent import _integrity_verdict
    st = Store(str(tmp_path))
    st.remember("fact", "x")
    good = _snapshot(st, tmp_path, "20261201-030000")
    assert _integrity_verdict(good) == (True, "")
    bad = str(tmp_path / "backups" / "solus-20261202-030000.db")
    with open(bad, "wb") as f:
        f.write(b"garbage" * 100)
    assert _integrity_verdict(bad) == (False, "")
    shut = str(tmp_path / "backups" / "solus-20261203-030000.db")
    with open(shut, "wb") as f:
        f.write(b"x")
    os.chmod(shut, 0o000)
    ok, why = _integrity_verdict(shut)
    assert ok is False and why, (ok, why)


def _real_trace_agent(store, tmp_path, tg=None):
    """The same agent with the REAL Stick.trace, so the trace line is checked.

    _agent stubs trace to nothing, which is why weekly_backup_bad has been
    unverified since before tonight: every trace in this file was swallowed
    (gate, 12-17).
    """
    a = _agent(store, tmp_path, tg)
    a._log_path = str(tmp_path / "solus.log")
    del a.trace                      # drop the stub, keep the real method
    return a


def _events(a):
    out = []
    with open(a._log_path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def test_the_unchecked_backup_is_traced_with_its_error(tmp_path, monkeypatch):
    import stick.agent as agent_mod
    st = Store(str(tmp_path))
    tg = FakeTG()
    a = _real_trace_agent(st, tmp_path, tg)
    monkeypatch.setattr(agent_mod, "_integrity_verdict",
                        lambda p: (False, "unable to open database file"))
    run(a._backup_run({"name": "weekly_backup"}))
    evs = [e for e in _events(a) if e.get("event", "").startswith(
        "weekly_backup")]
    assert [e["event"] for e in evs] == ["weekly_backup_unchecked"], evs
    assert evs[0]["err"] == "unable to open database file", evs


def test_the_failed_backup_is_traced(tmp_path, monkeypatch):
    import stick.agent as agent_mod
    st = Store(str(tmp_path))
    tg = FakeTG()
    a = _real_trace_agent(st, tmp_path, tg)
    monkeypatch.setattr(agent_mod, "_integrity_verdict", lambda p: (False, ""))
    run(a._backup_run({"name": "weekly_backup"}))
    evs = [e for e in _events(a) if e.get("event", "").startswith(
        "weekly_backup")]
    assert [e["event"] for e in evs] == ["weekly_backup_bad"], evs
    assert evs[0]["file"].startswith("solus-"), evs


def _opens_but_fails_integrity(path):
    """A database sqlite will open and answer from, whose own
    PRAGMA integrity_check reports damage. Not the same case as a garbage
    file: that raises DatabaseError on connect, and the skip catches it there,
    so a test built on one proves nothing about the integrity gate."""
    con = sqlite3.connect(str(path))
    con.execute("CREATE TABLE t(a TEXT, b TEXT)")
    con.execute("CREATE INDEX t_a ON t(a)")
    con.executemany("INSERT INTO t VALUES(?,?)",
                    [("A" * 200, "row%d" % i) for i in range(50)])
    con.commit()
    con.close()
    raw = open(path, "rb").read()
    at = raw.find(b"A" * 200)
    assert at > 0, "the record to damage was not found in the file"
    with open(path, "wb") as f:
        f.write(raw[:at] + b"B" * 200 + raw[at + 200:])
    probe = sqlite3.connect(str(path))      # it opens: the damage is a record
    try:
        verdict = probe.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        probe.close()
    assert verdict != "ok", "the file this test builds must fail its own check"
    return verdict


def test_a_snapshot_that_opens_but_fails_its_integrity_check_is_skipped(tmp_path):
    """The integrity gate on its own (12-17): a copy sqlite opens and answers
    from, whose check says its rows and its index disagree. A garbage file
    never reaches this gate - it raises DatabaseError first - so this is the
    only case that can hold it. With the gate gone the damaged copy wins on
    recency, which is the restore that loses his memory to a file that looks
    fine."""
    st = Store(str(tmp_path))
    st.remember("fact", "the good fact")
    _snapshot(st, tmp_path, "20261201-030000")
    _opens_but_fails_integrity(tmp_path / "backups" / "solus-20261203-030000.db")
    _wedge(tmp_path)
    st2 = Store(str(tmp_path))
    assert st2.restored_backup == "solus-20261201-030000.db"
    rows = st2.db.execute("SELECT text FROM memory").fetchall()
    assert any(r["text"] == "the good fact" for r in rows)


def _snapshot_reads_as(monkeypatch, size):
    """os.path.getsize says `size` for a weekly snapshot and the truth for
    every other file, so the cap is met without writing 45 MB to disk."""
    real = os.path.getsize

    def fake(p):
        name = os.path.basename(str(p))
        if (os.path.basename(os.path.dirname(str(p))) == "backups"
                and name.startswith("solus-") and name.endswith(".db")):
            return size
        return real(p)
    monkeypatch.setattr(os.path, "getsize", fake)


def test_a_snapshot_over_the_upload_cap_is_not_sent_and_says_so(
        tmp_path, monkeypatch):
    """Row 100: the off-host copy has a ceiling, 45 MB, under the bot's
    upload limit. A snapshot over it does not go to the owner, and that is
    traced as backup_offhost_skip with its size rather than left silent: a
    copy that quietly stops leaving the box is the failure this row is for.
    One at the cap still goes."""
    cap = 45 * 1024 * 1024
    st = Store(str(tmp_path))
    st.remember("fact", "backup me")

    tg = FakeTG()
    a = _real_trace_agent(st, tmp_path, tg)
    _snapshot_reads_as(monkeypatch, cap + 1)
    run(a._backup_run({"name": "weekly_backup"}))
    assert [p for k, p in tg.sent if k == "doc"] == []
    skips = [e for e in _events(a) if e.get("event") == "backup_offhost_skip"]
    assert len(skips) == 1, _events(a)
    assert skips[0]["size_mb"] == 45, skips
    # the snapshot itself is kept on the box: only the off-host copy skipped
    assert len(list((tmp_path / "backups").glob("solus-*.db"))) == 1

    time.sleep(1.1)                  # the next snapshot gets its own stamp
    tg2 = FakeTG()
    b = _real_trace_agent(st, tmp_path, tg2)
    b._log_path = str(tmp_path / "solus2.log")
    _snapshot_reads_as(monkeypatch, cap)
    run(b._backup_run({"name": "weekly_backup"}))
    assert len([p for k, p in tg2.sent if k == "doc"]) == 1
    assert not [e for e in _events(b)
                if e.get("event") == "backup_offhost_skip"], _events(b)
