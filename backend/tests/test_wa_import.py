"""WhatsApp history import: parser, staging, batches, resume, API."""
import asyncio, base64, io, json, time, zipfile
import pytest
from solus import waimport as W
from solus.config import Config, Provider
from solus.store import Store

ANDROID = """12/31/23, 9:41 PM - Messages and calls are end-to-end encrypted.
12/31/23, 9:41 PM - Asha: my sister Meera lives in Goa
and works at a bank
12/31/23, 9:42 PM - Tester: I'm moving to Exampletown in March
1/2/24, 10:05 AM - Asha: <Media omitted>
1/2/24, 10:06 AM - Tester: ok
1/3/24, 11:00 PM - Asha: my password is hunter2hunter2 lol
"""
IOS = """[31/12/2023, 21:41:05] Asha: planning a trip to Jaipur
[01/01/2024, 08:00:00] Tester: I prefer window seats always
"""


def cfg(**kw):
    c = Config(telegram_token_env="T", allowed_users=[1],
               providers=[Provider(name="p", base_url="https://x",
                                   api_key_env="K", model="m")])
    c.import_pace_s = 0
    for k, v in kw.items():
        setattr(c, k, v)
    return c


def test_parse_android_ios_and_order():
    r = W.parse(ANDROID)
    assert r["order"] == "mdy" and r["system"] == 1 and r["skipped"] == 1
    assert [m["sender"] for m in r["messages"]] == ["Asha", "Tester", "Tester", "Asha"]
    assert "works at a bank" in r["messages"][0]["text"]       # continuation joined
    assert time.localtime(r["messages"][0]["ts"])[:3] == (2023, 12, 31)
    i = W.parse(IOS)
    assert i["order"] == "dmy" and len(i["messages"]) == 2
    assert time.localtime(i["messages"][0]["ts"])[3] == 21
    # ambiguous dates use the default
    amb = "01/02/24, 9:00 AM - A: hello there friend\n"
    assert W.parse(amb, "dmy")["order"] == "dmy" and W.parse(amb, "mdy")["order"] == "mdy"
    # junk and empty never raise
    for junk in ("", "garbage\n\x00\x01", "[bad] x", None):
        assert W.parse(junk)["messages"] == []


def test_read_export_zip_and_bad():
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("WhatsApp Chat with Asha.txt", IOS)
    assert "Jaipur" in W.read_export(z.getvalue())
    assert "Jaipur" in W.read_export(("\ufeff" + IOS).encode())
    with pytest.raises(ValueError):
        W.read_export(b"PK\x03\x04notazip")
    e = io.BytesIO()
    with zipfile.ZipFile(e, "w") as f:
        f.writestr("pic.jpg", "x")
    with pytest.raises(ValueError):
        W.read_export(e.getvalue())


def test_stage_start_validation(tmp_path):
    st = Store(str(tmp_path))
    with pytest.raises(ValueError):
        W.stage(st, b"hello there")
    out = W.stage(st, ANDROID.encode(), "Asha chat")
    assert out["status"] == "staged" and out["total"] == 4
    assert {s["name"] for s in out["senders"]} == {"Asha", "Tester"}
    with pytest.raises(ValueError):
        W.start(st, out["id"], "Nobody", approve=True)
    assert W.start(st, out["id"], "Tester", approve=True)["status"] == "running"
    with pytest.raises(ValueError):
        W.start(st, out["id"], "Tester", approve=True)          # already running


def _chat(facts_by_call, calls):
    async def chat(msgs):
        calls.append(msgs[0]["content"])
        i = len(calls) - 1
        return json.dumps(facts_by_call[min(i, len(facts_by_call) - 1)])
    return chat


def test_batches_attribution_trust_and_cleanup(tmp_path):
    st = Store(str(tmp_path))
    out = W.stage(st, ANDROID.encode())
    W.start(st, out["id"], "Tester", approve=True)
    calls = []
    facts = [[{"kind": "fact", "text": "Asha's sister Meera lives in Goa", "who": "Asha"},
              {"kind": "plan", "text": "Tester is moving to Exampletown in March", "who": "owner"},
              {"kind": "fact", "text": "password is hunter2hunter2 for the bank", "who": "Asha"}]]
    asyncio.run(W.drive(st, _chat(facts, calls), cfg(import_batch_messages=10)))
    imp = W.get(st, out["id"])
    assert imp["status"] == "done" and imp["done"] == 4 and imp["facts"] == 2
    assert "OWNER: I'm moving to Exampletown" in calls[0] and "Asha: my sister" in calls[0]
    assert "hunter2hunter2" not in calls[0]                     # masked before the call
    rows = {r["text"]: r for r in st.db.execute("SELECT * FROM memory")}
    a = rows["Asha's sister Meera lives in Goa"]
    # HIS WORDS PLUS THE DAY HE MEANT (store.py -> dates.annotate): a stored
    # fact keeps the relative phrase as he said it and gains the absolute day
    # worked out when it was told, because the phrase would otherwise be
    # re-read against a different today at recall time. This test pinned the
    # bare sentence, so it went red the day the annotation landed while the
    # fact itself was still stored exactly as intended.
    b = next(r for r in rows.values()
             if r["text"].startswith("Tester is moving to Exampletown in March"))
    assert " (resolved: in march = " in b["text"], b["text"]
    assert (a["status"], a["trust"], a["source"]) == ("tentative", "peer", "whatsapp_import")
    assert (b["status"], b["trust"]) == ("tentative", "owner")
    assert not any("hunter2" in t for t in rows)                # secret fact dropped
    assert st.db.execute("SELECT count(*) FROM import_msgs").fetchone()[0] == 0   # raw purged
    # nothing leaked into the live chat
    assert st.db.execute("SELECT count(*) FROM messages").fetchone()[0] == 0


def test_resume_after_kill_no_double_apply(tmp_path):
    big = "\n".join(f"1/{(i % 28) + 1}/24, 9:{i % 60:02d} AM - {'Tester' if i % 2 else 'Asha'}: message number {i} about plans"
                    for i in range(25))
    st = Store(str(tmp_path))
    out = W.stage(st, big.encode())
    W.start(st, out["id"], "Tester", approve=True)
    calls = []
    c = cfg(import_batch_messages=10)
    n = {"k": 0}

    async def chat(msgs):
        n["k"] += 1
        if n["k"] == 2:
            raise asyncio.CancelledError()               # the process dies mid-import
        calls.append(1)
        return json.dumps([{"kind": "fact", "text": f"fact from batch {n['k']} here", "who": "owner"}])
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(W.drive(st, chat, c))
    assert W.get(st, out["id"])["done"] == 10                    # batch 1 committed, 2 not
    # restart
    st2 = Store(str(tmp_path))
    assert W.boot_recover(st2, True) == [out["id"]]
    asyncio.run(W.drive(st2, _chat([[{"kind": "fact", "text": "later fact one here", "who": "owner"}]], []), c))
    imp = W.get(st2, out["id"])
    assert imp["status"] == "done" and imp["done"] == 25
    assert W.boot_recover(st2, True) == []
    # auto_resume off: interrupted, not running
    st3 = Store(str(tmp_path / "b"))
    o3 = W.stage(st3, big.encode()); W.start(st3, o3["id"], "Tester", approve=True)
    W.boot_recover(st3, False)
    assert W.get(st3, o3["id"])["status"] == "interrupted"


def test_failure_pauses_with_error_and_caps(tmp_path):
    st = Store(str(tmp_path))
    out = W.stage(st, ANDROID.encode()); W.start(st, out["id"], "Tester", approve=True)

    async def boom(m):
        raise RuntimeError("provider down")
    asyncio.run(W.drive(st, boom, cfg(import_retries=1)))
    imp = W.get(st, out["id"])
    assert imp["status"] == "paused" and "provider down" in imp["error"] and imp["done"] == 0
    W.cancel(st, out["id"])                       # an open import dedupes a re-stage
    # fact cap
    out2 = W.stage(st, ANDROID.encode()); W.start(st, out2["id"], "Tester", approve=True)
    many = [{"kind": "fact", "text": f"distinct fact number {i} here", "who": "owner"} for i in range(5)]
    asyncio.run(W.drive(st, _chat([many], []), cfg(import_max_facts=2, import_facts_per_batch=8)))
    assert W.get(st, out2["id"])["facts"] == 2
    # garbage model output adds nothing and still finishes
    out3 = W.stage(st, IOS.encode()); W.start(st, out3["id"], "Tester", approve=True)
    async def junk(m): return "I cannot do that"
    asyncio.run(W.drive(st, junk, cfg()))
    assert W.get(st, out3["id"])["status"] == "done" and W.get(st, out3["id"])["facts"] == 0


def test_pause_cancel(tmp_path):
    st = Store(str(tmp_path))
    out = W.stage(st, ANDROID.encode()); W.start(st, out["id"], "Tester", approve=True)
    assert W.pause(st, out["id"])["status"] == "paused"
    asyncio.run(W.drive(st, _chat([[]], []), cfg()))           # nothing running
    assert W.get(st, out["id"])["done"] == 0
    assert W.cancel(st, out["id"])["status"] == "cancelled"
    assert st.db.execute("SELECT count(*) FROM import_msgs").fetchone()[0] == 0
    with pytest.raises(ValueError):
        W.start(st, out["id"], "Tester", approve=True)


def test_config_knobs_validate():
    c = cfg(); c.validate_ok = True
    for k, bad in (("import_batch_messages", 0), ("import_batch_chars", 10),
                   ("import_retries", 0), ("import_date_order", "x")):
        c = cfg(**{k: bad})
        c.app_api = True
        with pytest.raises(ValueError, match="import"):
            c.validate()


def test_char_cap_splits_batches_without_skipping(tmp_path):
    lines = "\n".join(f"1/{i + 1}/24, 9:00 AM - Asha: line {i} " + "word " * 80 for i in range(12))
    st = Store(str(tmp_path))
    out = W.stage(st, lines.encode()); W.start(st, out["id"], "Asha", approve=True, date_order="dmy")
    calls = []
    asyncio.run(W.drive(st, _chat([[]], calls), cfg(import_batch_messages=100, import_batch_chars=3000)))
    assert len(calls) > 1 and W.get(st, out["id"])["status"] == "done"
    seen = "".join(calls)
    assert all(f"line {i} " in seen for i in range(12))        # every line reached a call


AMBIG = "01/02/24, 9:00 AM - Asha: I start my new job on Monday\n02/03/24, 9:05 AM - Tester: congrats on the job\n"


def test_ambiguous_dates_need_a_choice_and_redate(tmp_path):
    st = Store(str(tmp_path))
    out = W.stage(st, AMBIG.encode())
    assert out["dates_ambiguous"] is True
    with pytest.raises(ValueError, match="approval"):
        W.start(st, out["id"], "Tester")
    with pytest.raises(ValueError, match="date_order"):
        W.start(st, out["id"], "Tester", approve=True)
    first_dmy = out["first_ts"]
    W.start(st, out["id"], "Tester", approve=True, date_order="mdy")
    imp = W.get(st, out["id"])
    assert imp["date_order"] == "mdy" and not imp["dates_ambiguous"]
    assert time.localtime(imp["first_ts"])[1:3] == (1, 2) and imp["first_ts"] != first_dmy


def test_facts_keep_original_dates_and_never_supersede(tmp_path):
    st = Store(str(tmp_path))
    live = st.remember("fact", "Tester lives in Mumbai", trust="owner")
    out = W.stage(st, ANDROID.encode()); W.start(st, out["id"], "Tester", approve=True)
    facts = [[{"kind": "fact", "text": "Tester lives in Exampletown now", "who": "owner", "date": "2023-12-31"},
              {"kind": "fact", "text": "Meera works at a bank in Goa", "who": "Asha", "date": "2030-01-01"}]]
    asyncio.run(W.drive(st, _chat(facts, []), cfg()))
    r = st.db.execute("SELECT ts, source FROM memory WHERE text='Tester lives in Exampletown now'").fetchone()
    assert time.localtime(r["ts"])[:3] == (2023, 12, 31) and r["source"] == "whatsapp_import"
    r2 = st.db.execute("SELECT ts FROM memory WHERE text LIKE 'Meera works%'").fetchone()
    assert time.localtime(r2["ts"])[:3] != (2030, 1, 1)           # out-of-range date ignored
    assert st.db.execute("SELECT superseded_by FROM memory WHERE id=?", (live,)).fetchone()[0] is None
    assert st.db.execute("SELECT status FROM memory WHERE id=?", (live,)).fetchone()[0] == "confirmed"


def test_reimport_is_idempotent_and_receipt(tmp_path):
    st = Store(str(tmp_path))
    out = W.stage(st, ANDROID.encode()); W.start(st, out["id"], "Tester", approve=True)
    f = [[{"kind": "fact", "text": "Meera lives in Goa for work", "who": "Asha", "date": "2023-12-31"}]]
    asyncio.run(W.drive(st, _chat(f, []), cfg()))
    rc = W.get(st, out["id"])["receipt"]
    assert rc["facts_stored"] == 1 and rc["system_lines"] == 1
    assert rc["media_or_deleted_skipped"] == 1 and rc["withheld_secret"] == 1
    again = W.stage(st, ANDROID.encode())
    assert again["total"] == 0 and again["receipt"]["duplicates"] == 4 and "warning" in again
    # a re-run of the same fact is a no-op in memory
    o2 = W.stage(st, ANDROID.replace("Meera", "Meera").encode())
    assert st.db.execute("SELECT count(*) FROM memory WHERE source='whatsapp_import'").fetchone()[0] == 1


def test_forget_scrubs_import_rows(tmp_path):
    st = Store(str(tmp_path))
    out = W.stage(st, ANDROID.encode())
    st.remember("fact", "Meera lives in Goa near the beach", source="whatsapp_import", trust="peer")
    rep = st.forget_now("Meera Goa")
    assert rep["removed"]["memories"] == 1 and rep["removed"]["history"] >= 1
    assert st.db.execute("SELECT count(*) FROM import_msgs WHERE text LIKE '%Meera%'").fetchone()[0] == 0
    assert st.recall("Meera Goa") == []


def test_peer_and_import_never_confirmed(tmp_path):
    st = Store(str(tmp_path))
    i = st.remember("fact", "Asha says the sky is green", status="confirmed", source="whatsapp_import", trust="peer")
    j = st.remember("fact", "Tester likes tea a lot", status="confirmed", source="whatsapp_import", trust="owner")
    for x in (i, j):
        assert st.db.execute("SELECT status FROM memory WHERE id=?", (x,)).fetchone()[0] == "tentative"


def test_cjk_and_dotted_headers():
    de = "31.12.23, 21:41 - Hans: wir fahren nach Berlin\n"
    iso = "2023-12-31, 21:41 - Li: see you soon\n"
    cjk = "2023/12/31 下午9:41 - Wang: 明天见面\n"
    assert W.parse(de)["messages"][0]["sender"] == "Hans"
    assert W.parse(iso)["order"] == "ymd"
    m = W.parse(cjk)["messages"]
    assert m and time.localtime(m[0]["ts"])[3] == 21


MIXED = "2024/03/15, 14:30 - Asha: iso style line here\n3/16/24, 2:31 PM - Tester: us style line here\n"


def test_ymd_line_does_not_corrupt_dmy_mdy_lines(tmp_path):
    r = W.parse(MIXED)              # 3/16/24 only fits mdy
    ts = {m["text"][:8]: m["ts"] for m in r["messages"]}
    assert time.localtime(ts["iso styl"])[:3] == (2024, 3, 15)
    assert time.localtime(ts["us style"])[:3] == (2024, 3, 16)   # not 2004


def test_conflicting_date_evidence_is_ambiguous(tmp_path):
    both = "15/01/24, 9:00 AM - A: day first line\n01/15/24, 9:01 AM - B: month first line\n"
    r = W.parse(both)
    assert r["order_certain"] is False
    st = Store(str(tmp_path))
    out = W.stage(st, both.encode())
    assert out["dates_ambiguous"] is True
    with pytest.raises(ValueError, match="date_order"):
        W.start(st, out["id"], "A", approve=True)


def test_mixed_styles_warns(tmp_path):
    both_styles = MIXED + "[16/03/2024, 14:32:00] Asha: bracket line too\n"
    st = Store(str(tmp_path))
    out = W.stage(st, both_styles.encode())
    assert out["receipt"]["mixed_styles"] is True and "mixes" in out.get("warning", "")
    assert len(out["senders"]) == 2


def test_double_staging_dedupes_against_open_import(tmp_path):
    st = Store(str(tmp_path))
    one = W.stage(st, ANDROID.encode())
    assert one["total"] == 4
    two = W.stage(st, ANDROID.encode())           # same file while #1 is open
    assert two["total"] == 0 and two["receipt"]["duplicates"] == 4
    W.cancel(st, two["id"]); W.cancel(st, one["id"])
    three = W.stage(st, ANDROID.encode())          # cancelled ones don't block
    assert three["total"] == 4


def test_stage_tz(tmp_path):
    st = Store(str(tmp_path))
    with pytest.raises(ValueError, match="timezone"):
        W.stage(st, ANDROID.encode(), tz="Mars/Olympus")
    a = W.stage(st, IOS.encode(), tz="Asia/Kolkata")
    W.cancel(st, a["id"])
    b = W.stage(st, IOS.encode(), tz="America/New_York")
    assert abs(a["first_ts"] - b["first_ts"]) > 3600       # tz moves the instants
    assert a["receipt"]["tz"] == "Asia/Kolkata"


def test_provider_weather_waits_out_not_parks(tmp_path):
    """AllProvidersDown is weather: the import waits it out (capped
    backoff, a note on its card) and only a SUSTAINED outage parks it.
    The daily budget is not weather: it parks."""
    import json as _json
    from solus.llm import AllProvidersDown, BudgetPaused
    st = Store(str(tmp_path))
    out = W.stage(st, ANDROID.encode())
    W.start(st, out["id"], "Tester", approve=True)
    calls = []

    async def chat(m):
        calls.append(1)
        if len(calls) <= 2:
            raise AllProvidersDown(60.0)
        return _json.dumps(
            [{"kind": "fact", "text": "Asha lives in Goa", "who": "Asha"}])
    c = cfg(import_retries=1)
    c.import_stall_backoff = (0.05, 0.05, 0.05)
    asyncio.run(W.drive(st, chat, c))
    imp = W.get(st, out["id"])
    assert imp["status"] == "done", imp["error"]

    # sustained outage: stalls exhausted, the import parks with the error
    st2 = Store(str(tmp_path / "two"))
    out2 = W.stage(st2, ANDROID.encode())
    W.start(st2, out2["id"], "Tester", approve=True)

    async def down(m):
        raise AllProvidersDown(60.0)
    c2 = cfg(import_retries=1)
    c2.import_stall_backoff = (0.01, 0.01)
    asyncio.run(W.drive(st2, down, c2))
    imp2 = W.get(st2, out2["id"])
    assert imp2["status"] == "paused" and "AllProvidersDown" in imp2["error"]
    # the parked note owns the wait: the raw error's "retry in Ns" would
    # say it comes back on its own seconds later (dogfood finding)
    assert "sustained provider outage" in imp2["error"]

    # the daily budget is not weather: parks without waiting it out
    st3 = Store(str(tmp_path / "three"))
    out3 = W.stage(st3, ANDROID.encode())
    W.start(st3, out3["id"], "Tester", approve=True)

    async def poor(m):
        raise BudgetPaused()
    asyncio.run(W.drive(st3, poor, c2))
    imp3 = W.get(st3, out3["id"])
    assert imp3["status"] == "paused" and "BudgetPaused" in imp3["error"]


def test_import_progress_is_a_registered_outbox_event():
    from solus.appapi import EVENT_TYPES
    # drive emitted import_progress all along and AppAPI.emit dropped
    # every one as an unknown type: the dogfood outbox never showed one
    assert "import_progress" in EVENT_TYPES


def test_drive_emits_progress_events(tmp_path):
    st = Store(str(tmp_path))
    out = W.stage(st, ANDROID.encode())
    W.start(st, out["id"], "Tester", approve=True)
    seen = []
    asyncio.run(W.drive(st, _chat([[]], []), cfg(import_batch_messages=2),
                        emit=lambda t, **kw: seen.append((t, kw))))
    statuses = [k.get("status") for t, k in seen if t == "import_progress"]
    assert "running" in statuses and "done" in statuses, statuses


import pytest as _pytest_env


@_pytest_env.fixture(autouse=True)
def _provider_keys_this_file_needs(monkeypatch):
    """The providers built here name these env vars, so the file states them
    rather than inheriting whatever the shell carries.  monkeypatch unsets
    them after every test.  (A clean sandbox raised "all providers
    unavailable" for a file that leaned on the shell - verifier 12-11.)"""
    for _v in ['K']:
        monkeypatch.setenv(_v, "test-key")
