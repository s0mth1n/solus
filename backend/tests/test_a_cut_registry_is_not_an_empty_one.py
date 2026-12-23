"""A registry that cannot be read is not a registry that holds nothing (#236).

Measured on 2de4729d: with `bg_jobs.json` truncated to
`{"job-1": {"pid": 123, "status": "run`, every caller answered exactly like a
brand-new data dir - `listing() []`, `status() {'found': False}`,
`reconcile() []`, `overview() []` - with no exception, no trace line and no
copy kept, and the next write replaced the only evidence of what had been
there. The write path replaces atomically, so this is a file damaged some
other way: a full disk, a torn write on a filesystem that does not give atomic
replace, or an operator's edit. The answer is the one the store already gives
a torn database: say so, and keep the damaged bytes.
"""
import json
import os
import time

from stick import bgjob


TRUNCATED = '{"job-1": {"pid": 123, "status": "run'


def _damage(d: str) -> str:
    path = os.path.join(d, "bg_jobs.json")
    with open(path, "w", encoding="utf-8") as f:
        f.write(TRUNCATED)
    return path


def _events(d: str, event: str) -> list:
    path = os.path.join(d, "log.jsonl")
    if not os.path.exists(path):
        return []
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            got = json.loads(line)
            if got.get("event") == event:
                out.append(got)
    return out


def _kept(d: str) -> list:
    return sorted(n for n in os.listdir(d) if ".corrupt-" in n)


def test_a_truncated_registry_is_traced_and_kept_aside(tmp_path):
    d = str(tmp_path)
    path = _damage(d)

    assert bgjob.listing(d) == []          # the caller still gets an answer

    said = _events(d, "bg_registry_unreadable")
    assert said, "a registry nobody can read said nothing"
    assert said[-1].get("path") == "bg_jobs.json", said[-1]
    assert said[-1].get("err"), "the line does not say why it could not read it"
    kept = _kept(d)
    assert kept, "the damaged registry was not kept"
    assert open(os.path.join(d, kept[0]), encoding="utf-8").read() == TRUNCATED
    assert not os.path.exists(path), "the damaged file is still in place"


def test_reconcile_answers_the_same_and_says_the_same(tmp_path):
    """Every reader goes through the one read, so the second one cannot be
    the quiet one."""
    d = str(tmp_path)
    _damage(d)

    assert bgjob.reconcile(d) == []
    assert bgjob.overview(d) == []
    assert bgjob.status("job-1", data_dir=d) == {"found": False}
    assert _events(d, "bg_registry_unreadable"), "reconcile said nothing"
    assert _kept(d), "reconcile kept nothing"


def test_the_next_write_does_not_eat_the_kept_copy(tmp_path):
    """The kept bytes are the evidence; a job starting afterwards must not
    replace them with a fresh registry."""
    d = str(tmp_path)
    _damage(d)
    bgjob.listing(d)
    kept_before = _kept(d)

    ws = os.path.join(d, "ws")
    os.makedirs(ws, exist_ok=True)
    rec = bgjob.start("echo hi", data_dir=d, cwd=ws)
    end = time.time() + 10
    while time.time() < end:
        if bgjob.status(rec["id"], data_dir=d).get("status") == "finished":
            break
        time.sleep(0.05)

    assert _kept(d) == kept_before, _kept(d)
    assert open(os.path.join(d, kept_before[0]), encoding="utf-8").read() \
        == TRUNCATED
    rows = bgjob.listing(d)
    assert [r["id"] for r in rows] == [rec["id"]], rows


def test_a_new_data_dir_says_nothing(tmp_path):
    """A box that has never run a job is not a lost record: no line, no copy."""
    d = str(tmp_path)
    assert bgjob.listing(d) == []
    assert bgjob.reconcile(d) == []
    assert _events(d, "bg_registry_unreadable") == []
    assert _kept(d) == []


def test_json_that_is_not_a_registry_is_kept_too(tmp_path):
    """A list where an object of rows belongs is a loss as well, and a silent
    {} would hide it just as well."""
    d = str(tmp_path)
    path = os.path.join(d, "bg_jobs.json")
    with open(path, "w", encoding="utf-8") as f:
        f.write('[{"id": "job-1"}]')

    assert bgjob.listing(d) == []
    said = _events(d, "bg_registry_unreadable")
    assert said and "list" in (said[-1].get("err") or ""), said
    assert _kept(d), "a registry of the wrong shape was not kept"
