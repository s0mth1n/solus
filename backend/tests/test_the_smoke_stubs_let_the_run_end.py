"""The smoke stubs must hand out new ids and must not outlive the run.

Both defects were found by the deploy rehearsal hanging after every check had
passed (main 12-18). Neither is in install.sh:

* TelegramStub.push took its message id from `len(self._updates) + 1` against a
  clock with ten slots a second. Drain the queue between two pushes in the same
  second - which polling does constantly - and both messages get the same id.
  The agent remembers the ids it has claimed and drops a repeat as a duplicate,
  so the second message is silently never answered. In the rehearsal that was
  the message pushed behind a hung poll: the agent took it, dropped it as a
  duplicate, and the answer the rehearsal waited 150s for could not come.
* The stub hangs a poll on purpose (`hang_next`), sleeping an hour inside a
  socketserver handler thread. Those threads are not daemons by default, so the
  interpreter waited for one at exit: the rehearsal finished its checks and
  then never printed a summary.
"""
import os
import subprocess
import sys
import tempfile
import time

from stick import rehearsal, smoke

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _drained(tg):
    """One poll, the way the client takes updates: empties the queue."""
    return tg._result("getUpdates", {})


def test_two_pushes_in_one_second_do_not_reuse_an_id():
    tg = smoke.TelegramStub(initial=False)
    try:
        tg.push(smoke.OWNER_ID, "ping")
        first = _drained(tg)
        assert len(first) == 1, first
        tg.push(smoke.OWNER_ID, "still there?")
        second = _drained(tg)
        assert len(second) == 1, second
        assert (second[0]["update_id"] != first[0]["update_id"]
                and second[0]["message"]["message_id"]
                != first[0]["message"]["message_id"]), (first, second)
    finally:
        tg.stop()


def test_a_hung_poll_does_not_keep_the_process_alive():
    """The stub sleeps an hour in a handler thread; the process must still be
    able to exit. A non-daemon handler thread made the rehearsal finish its
    checks and then hang at interpreter shutdown."""
    code = (
        "import sys, threading, time, urllib.request\n"
        "sys.path.insert(0, %r)\n"
        "from stick import smoke\n"
        "tg = smoke.TelegramStub(initial=False)\n"
        "tg.hang_next(0.0)\n"
        "def hang():\n"
        "    try:\n"
        "        urllib.request.urlopen(urllib.request.Request(\n"
        "            tg.url + '/getUpdates', data=b'{}',\n"
        "            headers={'Content-Type': 'application/json'}),\n"
        "            timeout=2)\n"
        "    except Exception:\n"
        "        pass\n"
        "threading.Thread(target=hang, daemon=True).start()\n"
        "time.sleep(1.0)\n"
        "tg.stop()\n"
        "print('exited cleanly')\n"
    ) % (HERE,)
    started = time.time()
    r = subprocess.run([sys.executable, "-c", code], capture_output=True,
                       text=True, timeout=30)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "exited cleanly" in r.stdout, r.stdout
    assert time.time() - started < 25, "the stub held the process open"


def test_a_bounded_wait_says_what_it_waited_for():
    """A rehearsal that fails here has to say what was missing, not print the
    elapsed time and an empty string."""
    tg = smoke.TelegramStub(initial=False)

    class _Alive:
        returncode = None

        def poll(self):
            return None

    try:
        got = rehearsal._wait_reply(tg, _Alive(), deadline=time.time() + 0.4,
                                      after=0,
                                      what="an answer to 'still there?'")
        assert got is None, got
        assert "an answer to 'still there?'" in tg.wait_note, tg.wait_note
        assert "still running" in tg.wait_note, tg.wait_note
    finally:
        tg.stop()


def _run_two_turns():
    """The agent, the stubs, and two messages through them."""
    import threading

    tg = smoke.TelegramStub(initial=False)
    model = smoke.ModelStub()
    tmp = tempfile.mkdtemp(prefix="smoke-two-")
    cfg = os.path.join(tmp, "c.yaml")
    with open(cfg, "w") as f:
        f.write(smoke.CONFIG.format(owner=smoke.OWNER_ID, base_url=model.url,
                                    data_dir=os.path.join(tmp, "data")))
    env = dict(os.environ)
    env.update({"STICK_TG_TOKEN": smoke.FAKE_TOKEN, "STICK_TG_ENABLED": "1",
                "STICK_TG_API": tg.url, "STICK_SMOKE_KEY": "smoke-key",
                "PYTHONUNBUFFERED": "1", "PYTHONPATH": HERE})
    out = []
    proc = subprocess.Popen([sys.executable, "-m", "stick", cfg], cwd=HERE,
                            env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)
    threading.Thread(target=smoke._drain, args=(proc.stdout, out),
                     daemon=True).start()
    return tg, model, proc, out


def test_a_second_turn_gets_the_model_answer_too():
    """The stub's window has to hold a conversation, not one turn.

    At context 8192 the second turn was refused with "Still nothing sent: the
    window is still too small for the rules and tools", and the rehearsal -
    which pushes several messages - waited for an answer that the stub itself
    had made impossible. One turn fit; two did not.
    """
    import time

    tg, model, proc, out = _run_two_turns()
    try:
        deadline = time.time() + 60
        while time.time() < deadline and not any("solus up" in ln
                                                 for ln in out):
            time.sleep(0.2)
        assert any("solus up" in ln for ln in out), "\n".join(out[-20:])
        answers = []
        for text in ("ping", "still there?"):
            n = len(tg.sent)
            tg.push(smoke.OWNER_ID, text)
            deadline = time.time() + 45
            got = None
            while time.time() < deadline and got is None:
                with tg._lock:
                    new = [t for _c, t in tg.sent[n:]
                           if smoke.REPLY.lower()[:20] in t.lower()]
                if new:
                    got = new[-1]
                else:
                    time.sleep(0.2)
            assert got is not None, (f"no answer to {text!r}",
                                     [t for _c, t in tg.sent[n:]],
                                     "\n".join(out[-20:]))
            answers.append(got)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
        tg.stop()
        model.stop()
    for a in answers:
        assert smoke.REPLY.lower()[:20] in a.lower(), (a, "\n".join(out[-25:]))
    assert model.requests >= 2, model.requests
