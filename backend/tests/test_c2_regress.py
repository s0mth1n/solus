"""Pinned: C2 changed fact supersedes the old row (regressed @026844a)."""
import tempfile
from solus.store import Store
from solus.agent import _keep_owner_currency


def test_c2_time_change_with_extra_words_supersedes():
    s = Store(tempfile.mkdtemp())
    a = s.remember("fact", "mom's flight lands at 6 pm on Sunday, indigo",
                   source="chat", trust="owner")
    b = s.remember("fact", "mom's flight lands at 7pm on Sunday via Indigo",
                   source="chat", trust="owner")
    live = [r["id"] for r in s.db.execute(
        "SELECT id FROM memory WHERE superseded_by IS NULL")]
    assert live == [b] and a != b


def test_different_subject_not_swapped():
    s = Store(tempfile.mkdtemp())
    s.remember("fact", "gym session is at 6am on weekdays",
               source="chat", trust="owner")
    s.remember("fact", "dentist visit is at 4pm on friday",
               source="chat", trust="owner")
    assert s.db.execute("SELECT count(*) c FROM memory WHERE "
                        "superseded_by IS NULL").fetchone()["c"] == 2


def test_rupees_not_turned_into_dollars():
    assert _keep_owner_currency("crux budget is $1800", "crux budget 1800 rupees") \
        == "crux budget is 1800 rupees"
    assert _keep_owner_currency("costs $5", "it costs $5") == "costs $5"


def test_parallel_writers_make_one_row():
    import threading
    s = Store(tempfile.mkdtemp())
    out = []

    def w():
        out.append(s.remember("fact", "tablecraft launch is on the 18th",
                              source="chat", trust="owner"))
    ts = [threading.Thread(target=w) for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert s.db.execute("SELECT count(*) c FROM memory WHERE "
                        "superseded_by IS NULL").fetchone()["c"] == 1


def test_bare_restatement_does_not_replace_dated_row():
    s = Store(tempfile.mkdtemp())
    a = s.remember("fact", "surat client owes 46k, due on the 20th",
                   source="chat", trust="owner")
    s.remember("fact", "surat client owes 46k", source="chat", trust="owner")
    live = [r["id"] for r in s.db.execute(
        "SELECT id FROM memory WHERE superseded_by IS NULL")]
    assert live == [a]


def test_dated_row_supersedes_earlier_bare_row():
    s = Store(tempfile.mkdtemp())
    s.remember("fact", "surat client owes 46k", source="chat", trust="owner")
    b = s.remember("fact", "surat client owes 46k, due on the 20th",
                   source="chat", trust="owner")
    live = [r["id"] for r in s.db.execute(
        "SELECT id FROM memory WHERE superseded_by IS NULL")]
    assert live == [b]
