"""A worker's final report requires the verify step: run the check or
re-open the artifact, only then report done."""
from test_core import make_app, run


def _drive(app, tid, title="build the script", brief="make it and check it"):
    async def go():
        await app._worker_run(tid, title, brief)
        return await app.results.get()
    return run(go())


def test_done_after_mutation_without_verify_is_nudged(tmp_path):
    script = {"worker": [
        {"tool_calls": [("write_file", {"path": "out/x.py",
                                        "content": "print(1)"})]},
        {"content": "done, wrote the script"},      # no verify: bounced
        {"tool_calls": [("shell", {"command": "python3 -m pytest -q"})]},
        {"content": "tests pass, the script works"}]}
    app, srv = make_app(tmp_path, script)
    tid = app.store.task_create("build the script", "make it and check it")
    res = _drive(app, tid)
    assert res["ok"]
    # the nudge went to the worker before its report was accepted
    last = srv.requests[-1].get("messages", [])
    nudges = [m for m in last if m.get("role") == "user"
              and "Verify it first" in (m.get("content") or "")]
    assert len(nudges) == 1
    srv.stop()


def test_done_with_verify_after_mutation_passes_clean(tmp_path):
    script = {"worker": [
        {"tool_calls": [("write_file", {"path": "out/x.py",
                                        "content": "print(1)"})]},
        {"tool_calls": [("shell", {"command": "python3 -m pytest -q"})]},
        {"content": "tests pass, the script works"}]}
    app, srv = make_app(tmp_path, script)
    tid = app.store.task_create("build the script", "make it and check it")
    res = _drive(app, tid)
    assert res["ok"]
    last = srv.requests[-1].get("messages", [])
    nudges = [m for m in last if m.get("role") == "user"
              and "Verify it first" in (m.get("content") or "")]
    assert not nudges
    srv.stop()


def test_readonly_task_needs_no_verify(tmp_path):
    script = {"worker": [
        {"tool_calls": [("shell", {"command": "cat notes.txt"})]},
        {"content": "the file says hello"}]}
    app, srv = make_app(tmp_path, script)
    tid = app.store.task_create("read notes", "what does notes.txt say")
    res = _drive(app, tid)
    assert res["ok"]
    last = srv.requests[-1].get("messages", [])
    nudges = [m for m in last if m.get("role") == "user"
              and "Verify it first" in (m.get("content") or "")]
    # cat is not a check command, but nothing was mutated: no nudge
    assert not nudges
    srv.stop()


def test_verify_nudge_fires_only_once(tmp_path):
    script = {"worker": [
        {"tool_calls": [("write_file", {"path": "out/x.py",
                                        "content": "print(1)"})]},
        {"content": "done"},
        {"content": "still done, trust me"},   # second bare done: accepted
        ]}
    app, srv = make_app(tmp_path, script)
    tid = app.store.task_create("build the script", "make it and check it")
    res = _drive(app, tid)
    assert res["ok"]
    last = srv.requests[-1].get("messages", [])
    nudges = [m for m in last if m.get("role") == "user"
              and "Verify it first" in (m.get("content") or "")]
    assert len(nudges) == 1
    srv.stop()


# ---------- the front checks the claim before the result goes out ----------
# The acceptance verifier kept catching these by hand: a worker reporting
# "done" with nothing behind it. These drive the app through its front door -
# a real turn, a real delegate, the real delivery loop - and read what he
# would have been sent.

import asyncio


def _front_door(app, text="do the thing", message_id=1):
    """Run one turn through app.handle and return what he was sent."""
    async def go():
        delivery = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": text, "message_id": message_id})
            # WAIT FOR THE JOB TO END AND THE CHAT TO GO QUIET, NOT FOR THE
            # FIRST LINE (12-23). The first line can be the start line ("Looking
            # at that now."), which goes out by design when the job takes
            # longer than its wait; on a loaded CI runner it did, this returned
            # with only that line, and the answer under test came after (main
            # CI, 4 runs, all three tests here).
            quiet, last = 0.0, -1
            for _ in range(400):
                n = len(app.tg.sent)
                if n != last:
                    last, quiet = n, 0.0
                else:
                    quiet += 0.05
                if n and quiet >= 0.5 and not app.store.running_tasks():
                    break
                await asyncio.sleep(0.05)
            return [b for k, b in app.tg.sent if k in ("text", "doc")]
        finally:
            delivery.cancel()
    return run(asyncio.wait_for(go(), timeout=60))


def _delegate_script(worker_steps, brief="what does the lease say",
                     title="the lease"):
    return {"front": [
        {"tool_calls": [("delegate_task", {"title": title,
                                           "brief": brief})]},
        {"content": "On it."}],
        "worker": worker_steps}


def test_a_worker_that_claims_a_file_it_never_made_is_caught(tmp_path):
    (tmp_path / "notes.txt").write_text("the lease runs to March\n")
    app, srv = make_app(tmp_path, _delegate_script([
        {"tool_calls": [("read_file", {"path": "notes.txt"})]},
        {"content": "I've saved the summary as lease.pdf."}]))
    texts = _front_door(app, "what does my lease say")
    assert not any("I've saved" in t for t in texts), texts
    # what he reads names the file that was not found, whichever guard in
    # the chain speaks last (this one and the older referent line both do)
    joined = " ".join(texts)
    assert "lease.pdf" in joined, texts
    assert ("was not found" in joined
            or "don't have a file called lease.pdf" in joined), texts
    srv.stop()


def test_a_worker_that_claims_a_send_it_never_made_is_caught(tmp_path):
    (tmp_path / "notes.txt").write_text("the deposit is two months\n")
    app, srv = make_app(tmp_path, _delegate_script([
        {"tool_calls": [("read_file", {"path": "notes.txt"})]},
        {"content": "The deposit is two months. I've emailed Ana the "
                    "summary."}]))
    texts = _front_door(app, "what does my lease say")
    assert not any("emailed Ana" in t for t in texts), texts
    assert any("Nothing was sent" in t for t in texts), texts
    # the true part of the answer is kept: only the claim comes out
    assert any("two months" in t for t in texts), texts
    srv.stop()


def test_a_worker_that_claims_a_store_write_it_never_made_is_caught(
        tmp_path):
    app, srv = make_app(tmp_path, _delegate_script([
        {"content": "I've saved your lease dates to memory."}],
        brief="remember my lease dates", title="lease dates"))
    texts = _front_door(app, "remember my lease dates")
    assert not any("saved your lease dates" in t for t in texts), texts
    assert any("not saved" in t for t in texts), texts
    srv.stop()


def test_a_claim_backed_by_the_real_file_is_left_alone(tmp_path):
    app, srv = make_app(tmp_path, _delegate_script([
        {"tool_calls": [("write_file", {"path": "out/summary.txt",
                                        "content": "the lease runs to March"})]},
        {"content": "I've saved the summary as summary.txt."}],
        brief="summarise my lease into a text file", title="lease summary"))
    texts = _front_door(app, "summarise my lease into a text file")
    assert any("saved the summary as summary.txt" in t for t in texts), texts
    assert not any("was not found" in t for t in texts), texts
    srv.stop()


def test_a_result_that_claims_nothing_is_never_touched(tmp_path):
    (tmp_path / "notes.txt").write_text("the lease runs to March\n")
    app, srv = make_app(tmp_path, _delegate_script([
        {"tool_calls": [("read_file", {"path": "notes.txt"})]},
        {"content": "The lease runs to March, with two months' deposit."}]))
    texts = _front_door(app, "what does my lease say")
    assert any("runs to March" in t for t in texts), texts
    assert not any("was not found" in t or "not saved" in t for t in texts)
    srv.stop()


# ---------- the check itself ----------

from stick import verify as _vf


def test_a_file_claim_with_no_file_names_the_file_that_was_not_found():
    out, dropped, emptied = _vf.worker_result(
        "I've saved the summary as lease.pdf.", acts={"read_file"})
    assert dropped == ["file"] and emptied
    assert out == ("lease.pdf was not found: no file came out of this run, "
                   "so nothing is attached.")


def test_a_file_claim_backed_by_the_file_on_disk_is_kept():
    out, dropped, _ = _vf.worker_result(
        "I've saved the summary as lease.pdf.", acts={"write_file"},
        files=["/tmp/w1/lease.pdf"])
    assert dropped == [] and "saved the summary" in out


def test_a_send_claim_needs_a_send_and_a_store_claim_needs_a_write():
    out, dropped, _ = _vf.worker_result(
        "I have emailed Ana the summary.", acts={"read_file"})
    assert dropped == ["send"] and "Nothing was sent" in out
    out, dropped, _ = _vf.worker_result(
        "I saved it to memory.", acts={"read_file"})
    assert dropped == ["store"] and "not saved" in out
    out, dropped, _ = _vf.worker_result(
        "I saved it to memory.", acts={"remember"})
    assert dropped == [] and out == "I saved it to memory."


def test_the_true_part_of_a_result_survives_the_claim_being_dropped():
    out, dropped, emptied = _vf.worker_result(
        "The deposit is two months. I've emailed Ana the summary.",
        acts={"read_file"})
    assert dropped == ["send"] and not emptied
    assert out.startswith("The deposit is two months.")
    assert "Nothing was sent" in out


def test_a_result_that_claims_nothing_is_left_exactly_as_written():
    body = "The lease runs to March, with two months' deposit."
    out, dropped, emptied = _vf.worker_result(body, acts=set())
    assert out == body and dropped == [] and not emptied


def test_a_sentence_that_says_it_did_not_do_the_thing_is_not_a_claim():
    body = "Nothing was sent and I could not make the file."
    out, dropped, _ = _vf.worker_result(body, acts=set())
    assert out == body and dropped == []


def test_a_record_that_could_not_be_read_is_not_a_verdict():
    body = "I've saved the summary as lease.pdf."
    out, dropped, _ = _vf.worker_result(body, acts=set(), recorded=False)
    assert out == body and dropped == []


def test_a_check_that_errors_is_not_a_pass(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("store went away")
    monkeypatch.setattr(_vf, "_sentences", boom)
    out, dropped, _ = _vf.worker_result(
        "I've saved the summary as lease.pdf.", acts=set())
    assert dropped == ["unchecked"]
    assert "could not be checked" in out
    assert "saved the summary" not in out
