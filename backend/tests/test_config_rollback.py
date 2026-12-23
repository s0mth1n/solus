"""A bad config edit does not take him offline, and does not happen silently.

The last config that loaded is kept, and put back when the next one will not
load. The rollback is bounded to one attempt per start, and the rejected file
is kept because it is the only thing he can look at to see what he typed.
Written here, not adapted from any other project.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from stick import configguard  # noqa: E402

GOOD = """
telegram:
  enabled: true
  allowed_users: [123456789]
paths:
  data: "{data}"
providers:
  - name: p1
    base_url: "http://127.0.0.1:1"
    api_key_env: K1
    model: m1
"""


def _write(tmp_path, text, name="config.yaml"):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return str(p)


def test_a_good_config_is_snapshotted(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    cfg = _write(tmp_path, GOOD.format(data=data))
    assert configguard.snapshot(cfg, str(data))
    snap = data / configguard.SNAPSHOT
    assert snap.exists() and snap.read_text() == open(cfg).read()


def test_a_bad_edit_puts_the_last_good_config_back_and_keeps_the_rejected_one(
        tmp_path):
    from stick import config as config_mod
    data = tmp_path / "data"
    data.mkdir()
    good = GOOD.format(data=data)
    cfg = _write(tmp_path, good)
    configguard.snapshot(cfg, str(data))

    # the edit that breaks it
    _write(tmp_path, good + "\n  bad: [unclosed\n")
    try:
        config_mod.load(cfg)
        raised = None
    except Exception as e:  # noqa: BLE001
        raised = e
    assert raised is not None, "the broken config loaded, so nothing to test"

    note = configguard.rollback(cfg, str(data),
                                f"{type(raised).__name__}: {raised}")
    assert note and note["restored"]
    # the config loads again, on the last good one
    config_mod.load(cfg)
    # and what he typed is still there to look at
    kept = [f for f in os.listdir(str(data)) if f.startswith("config.rejected-")]
    assert len(kept) == 1, kept
    assert "bad: [unclosed" in (data / kept[0]).read_text()
    # the line names the file he edited
    line = configguard.line(note)
    assert kept[0] in line and "didn't load" in line


def test_no_snapshot_means_no_invention(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    cfg = _write(tmp_path, "telegram: [\n")
    assert configguard.rollback(cfg, str(data), "boom") is None
    assert not (data / configguard.NOTE).exists()


def test_the_restore_is_attempted_once_and_a_bad_snapshot_still_fails(
        tmp_path):
    """Bounded: if the snapshot itself will not load, the start fails and
    nothing loops. This is the failure mode that turns offline-and-silent
    into offline-and-flapping."""
    from stick import config as config_mod
    from stick.__main__ import check
    data = tmp_path / "data"
    data.mkdir()
    # broken in a way that still names its data dir, which is the common
    # break (a bad value, a stray bracket) and the one the rollback must reach
    cfg = _write(tmp_path, f"paths:\n  data: \"{data}\"\ntelegram: [\n")
    (data / configguard.SNAPSHOT).write_text("also: [broken\n")   # broken too
    rc = check(cfg)
    assert rc == 1, "a start that cannot be repaired must fail, not pretend"
    # one rejected copy, not one per attempt
    kept = [f for f in os.listdir(str(data)) if f.startswith("config.rejected-")]
    assert len(kept) == 1, kept


def test_the_note_is_said_once_at_boot(tmp_path):
    """The preflight prints to a journal he does not read; the line that
    reaches him is the boot's, and it is taken once."""
    import asyncio
    sys.path.insert(0, os.path.dirname(__file__))
    from test_fixes import make_app, run

    app, srv = make_app(tmp_path, {"front": [], "worker": [], "quick": []})
    note = {"restored": True, "why": "ParserError: bad indent",
            "rejected": str(tmp_path / "data" / "config.rejected-20261217.yaml"),
            "snapshot": str(tmp_path / "data" / configguard.SNAPSHOT),
            "ts": 0}
    app._config_note = note

    async def go():
        await app._boot_recovery()
        texts = [b for k, b in app.tg.sent if k == "text"]
        assert len([t for t in texts if "didn't load" in t]) == 1, texts
        assert "config.rejected-20261217.yaml" in texts[0], texts
        assert app._config_note is None
        await app._boot_recovery()          # a second boot says nothing
        texts2 = [b for k, b in app.tg.sent if k == "text"]
        assert texts2 == texts, texts2
    run(asyncio.wait_for(go(), timeout=30))
    srv.stop()
