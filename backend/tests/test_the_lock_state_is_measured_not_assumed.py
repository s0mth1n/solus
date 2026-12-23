"""A lock we could not take is not a lock someone holds (12-19).

`health.lock_state` read any OSError from flock() as "held", and "held" is how
health decides the process is up (`up = lock == "held" or _alive(pid)`). A
flock that failed for its own reason - no locks on this filesystem, a bad
descriptor, an interrupt - therefore reported a live agent on the strength of a
call that never answered.

Only the codes that mean "another process holds it" say held now; anything else
is "unknown", which every caller already treats as not evidence of up.
"""
import errno
import fcntl

from stick import health


def _lock_file(tmp_path):
    p = tmp_path / "solus.lock"
    p.write_text("")
    return str(tmp_path)


def test_a_flock_that_failed_for_its_own_reason_is_not_a_live_agent(
        tmp_path, monkeypatch):
    data = _lock_file(tmp_path)

    def boom(fd, op):
        raise OSError(errno.ENOLCK, "no locks available")

    monkeypatch.setattr(fcntl, "flock", boom)
    assert health.lock_state(data) == "unknown"


def test_a_lock_someone_else_holds_is_still_held(tmp_path, monkeypatch):
    data = _lock_file(tmp_path)

    def taken(fd, op):
        raise OSError(errno.EAGAIN, "resource temporarily unavailable")

    monkeypatch.setattr(fcntl, "flock", taken)
    assert health.lock_state(data) == "held"


def test_a_free_lock_is_still_free(tmp_path, monkeypatch):
    data = _lock_file(tmp_path)

    def free(fd, op):
        return None

    monkeypatch.setattr(fcntl, "flock", free)
    assert health.lock_state(data) == "free"
