"""A deaf poller must be said to him, once, and the recovery once (12-18).

Health returns ok false and an exit code when the poller is deaf, and nobody on
the box read it: the watcher's channel signal answers about the app api when it
is on (it is, on his box), and its full pass is ten minutes apart. So the inner
defect was fixed and the outer one - a check whose answer no one consumes - was
not.

The asymmetry that makes this fixable: a deaf poller still has a working send
path. The agent can speak when it cannot hear. So the poller gets its own
signal, checked every minute, in his words, once per episode, with a recovery
line. These cases drive the Watcher directly - its state machine is the thing
that decides "once", so that is what they pin.
"""
import json
import time

import pytest

from stick import watch as watch_mod

@pytest.fixture(autouse=True)
def _his_zone(monkeypatch):
    """THE ZONE THIS FILE MEANS, PINNED HERE (12-18). These tests read the
    local hour - one line per episode inside the same hour - so they were
    silently depending on whatever zone the process happened to be in. With
    TZ unset they fail, and with TZ=UTC they fail, which is what a machine
    without the owner's zone would do on its first run. Pinned where the
    assumption is, not in a shared conftest where every other file's zone
    assumption would become invisible."""
    monkeypatch.setenv("TZ", "Asia/Calcutta")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()



class _Store:
    def __init__(self):
        self.kv = {}

    def kv_get(self, key, default=""):
        return self.kv.get(key, default)

    def kv_set(self, key, value):
        self.kv[key] = value


class _Cfg:
    telegram_enabled = True
    app_api = True
    app_port = 8787
    data_dir = "/tmp/does-not-matter"
    selfmon_minutes = 10
    quiet_hours_start = -1
    quiet_hours_end = -1
    disk_warn_percent = 90
    providers = []


def _watcher(age_s, stopped=""):
    store = _Store()
    said = []
    if age_s is not None:
        store.kv_set("tg_last_poll", f"{time.time() - age_s:.3f}")
    if stopped:
        store.kv_set("poll_stopped", stopped)

    async def send(text):
        said.append(text)

    w = watch_mod.Watcher(store, _Cfg(), send)
    return w, said, store


def _tick(w, times=1):
    import asyncio
    for _ in range(times):
        asyncio.run(w.tick(only=("poller",)))


def test_a_healthy_poller_says_nothing():
    w, said, _ = _watcher(5)
    _tick(w, 4)
    assert said == [], said


def test_a_slow_poll_is_not_a_deaf_one():
    """The first slow poll must not fire: 45s of read timeout plus a backoff is
    a slow poll, not a broken channel."""
    w, said, _ = _watcher(60)
    _tick(w, 4)
    assert said == [], said


def test_a_deaf_poller_is_said_once_in_his_words():
    w, said, _ = _watcher(400)
    _tick(w, 5)
    assert len(said) == 1, said
    assert said[0] == watch_mod.POLLER_WORDS, said[0]
    assert "stopped receiving your messages" in said[0], said[0]
    # not the diagnostic
    assert "poll" not in said[0].lower(), said[0]


def test_recovery_is_said_once_and_the_episode_is_over():
    w, said, store = _watcher(400)
    _tick(w, 3)
    assert len(said) == 1, said
    store.kv_set("tg_last_poll", f"{time.time():.3f}")   # it polls again
    _tick(w, 3)
    assert len(said) == 2, said
    assert said[1] == watch_mod.POLLER_BACK, said[1]
    # and a later healthy tick says nothing more
    _tick(w, 3)
    assert len(said) == 2, said


def test_a_flapping_poller_is_one_line_per_episode_not_one_per_check():
    w, said, store = _watcher(400)
    _tick(w, 3)
    assert len(said) == 1, said
    # back up
    store.kv_set("tg_last_poll", f"{time.time():.3f}")
    _tick(w, 3)
    assert len(said) == 2, said
    # deaf again inside the same hour: one more line, not a stream
    store.kv_set("tg_last_poll", f"{time.time() - 400:.3f}")
    _tick(w, 5)
    assert len(said) == 3, said
    assert said[2] == watch_mod.POLLER_WORDS, said[2]


def test_a_box_that_boots_deaf_says_so_on_the_first_pass():
    """The baseline pass records state and says nothing - right for a change,
    wrong for a fault that was there before the first pass."""
    w, said, _ = _watcher(900)
    _tick(w, 1)
    assert said == [watch_mod.POLLER_WORDS], said


def test_a_poller_that_gave_up_is_deaf_too():
    w, said, _ = _watcher(10, stopped="the poll loop returned on its own")
    _tick(w, 3)
    assert len(said) == 1, said
    assert said[0] == watch_mod.POLLER_WORDS, said[0]


def test_telegram_off_is_not_a_deaf_poller():
    class _NoTg(_Cfg):
        telegram_enabled = False

    store = _Store()
    said = []

    async def send(text):
        said.append(text)

    w = watch_mod.Watcher(store, _NoTg(), send)
    _tick(w, 3)
    assert said == [], said
    assert json.loads(store.kv_get("selfmon_state", "{}")) == {}, \
        store.kv_get("selfmon_state", "{}")


def test_a_line_that_could_not_be_sent_is_not_marked_said():
    """The channel that is broken is the one the notice travels over.

    A send that raises must not leave the fault recorded as told: the state was
    persisted before the send, so without the rollback the line was suppressed
    for REPEAT_AFTER_S (six hours) after a message that never arrived. The next
    pass has to try again. The box here starts healthy, so the fault is a
    change and not the baseline pass.
    """
    import asyncio

    store = _Store()
    store.kv_set("tg_last_poll", f"{time.time():.3f}")
    attempts = []

    async def send(text):
        attempts.append(text)
        raise RuntimeError("telegram is the thing that is broken")

    w = watch_mod.Watcher(store, _Cfg(), send)
    asyncio.run(w.tick(only=("poller",)))          # baseline: healthy, silent
    assert attempts == [], attempts
    store.kv_set("tg_last_poll", f"{time.time() - 400:.3f}")
    for _ in range(4):
        try:
            asyncio.run(w.tick(only=("poller",)))
        except RuntimeError:
            pass
    # it tried, it failed, and it kept trying: never suppressed as if it had
    # been told
    assert len(attempts) >= 2, attempts
    assert all(a == watch_mod.POLLER_WORDS for a in attempts), attempts
    assert "line:poller" not in json.loads(
        store.kv_get("selfmon_last_sent", "{}")), store.kv_get(
            "selfmon_last_sent")


def _his_hour(hour: int) -> float:
    """An instant at `hour` in his zone, for a watcher handed a clock."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    return datetime(2026, 12, 20, hour, 0,
                    tzinfo=ZoneInfo("Asia/Calcutta")).timestamp()


def test_a_poller_that_goes_deaf_at_three_in_the_morning_is_said_at_once():
    """THE QUIET WINDOW IS NOT A REASON TO SIT ON THIS ONE (12-20).

    Every other degraded line can wait for morning: it is news he reads over
    breakfast. This one cannot. It says the box cannot hear him, and the hours
    the window covers are the ones he is most likely to be awake and talking
    to it, so holding it until 07:00 is the silence the line exists to break.

    It was held: the poller was in the baseline pass's speak-now set and not
    in the change pass's, so a box that came up deaf said so and a box that
    went deaf after a healthy start said nothing at all. That is also why the
    two cases above went red on CI at 06:00 UTC and green on the box at noon -
    they were reading the hour the suite ran at, not the hour they pinned.
    """
    store = _Store()
    said = []

    async def send(text):
        said.append(text)

    class _Night(_Cfg):
        timezone = "Asia/Calcutta"

    store.kv_set("tg_last_poll", f"{time.time():.3f}")
    w = watch_mod.Watcher(store, _Night(), send, now=lambda: _his_hour(3))
    _tick(w)                            # baseline: healthy, so it says nothing
    assert said == [], said
    store.kv_set("tg_last_poll", f"{time.time() - 400:.3f}")
    _tick(w, 3)
    assert said == [watch_mod.POLLER_WORDS], said
    # and the recovery, at that hour, is not held either
    store.kv_set("tg_last_poll", f"{time.time():.3f}")
    _tick(w, 3)
    assert said == [watch_mod.POLLER_WORDS, watch_mod.POLLER_BACK], said
