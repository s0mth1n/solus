"""The app-side half of row 70, checked where it can be checked.

The Android module cannot be compiled in this environment (no SDK, no gradle),
so the behaviour of the alarm lives in `android/core` as pure Kotlin with JUnit
tests, and this file pins the wiring around it: the receivers the manifest
declares, the permissions they need, the socket methods the agent calls, and
the fact that the record survives a reboot because it is written to prefs.

A wiring check is not a behaviour test and does not pretend to be: it cannot
tell whether the alarm fires. It can tell whether the pieces that make it fire
are still plugged into each other, which is the part that rots silently.
"""
import os
import re
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
# tests live in backend/tests, so the repo root is two levels up
ANDROID = os.path.join(os.path.dirname(os.path.dirname(HERE)), "android")
APP = os.path.join(ANDROID, "app", "src", "main")
NS = "{http://schemas.android.com/apk/res/android}"


def _manifest():
    return ET.parse(os.path.join(APP, "AndroidManifest.xml")).getroot()


def _read(rel):
    with open(os.path.join(ANDROID, rel), encoding="utf-8") as f:
        return f.read()


def test_the_manifest_declares_both_receivers_and_their_permissions():
    root = _manifest()
    perms = {p.get(NS + "name") for p in root.findall("uses-permission")}
    assert "android.permission.RECEIVE_BOOT_COMPLETED" in perms, perms
    assert ("android.permission.SCHEDULE_EXACT_ALARM" in perms
            or "android.permission.USE_EXACT_ALARM" in perms), perms
    recv = {r.get(NS + "name"): r
            for r in root.find("application").findall("receiver")}
    assert ".a11y.AlarmReceiver" in recv, recv
    assert ".a11y.BootReceiver" in recv, recv
    # neither receiver is reachable from outside the app
    for name in (".a11y.AlarmReceiver", ".a11y.BootReceiver"):
        assert recv[name].get(NS + "exported") == "false", name


def test_the_boot_receiver_listens_for_a_reboot_and_a_reinstall():
    actions = set()
    for r in _manifest().find("application").findall("receiver"):
        if r.get(NS + "name") != ".a11y.BootReceiver":
            continue
        for f in r.findall("intent-filter"):
            for a in f.findall("action"):
                actions.add(a.get(NS + "name"))
    assert "android.intent.action.BOOT_COMPLETED" in actions, actions
    assert "android.intent.action.MY_PACKAGE_REPLACED" in actions, actions


def test_the_alarm_is_exact_and_survives_doze():
    src = _read("app/src/main/kotlin/dev/stick/app/a11y/Alarms.kt")
    assert "setExactAndAllowWhileIdle" in src, src[:200]
    assert "canScheduleExactAlarms" in src, "no check for the user's grant"
    # the fallback still wakes the process, and the app says it may be late
    assert "setAndAllowWhileIdle" in src, src[:200]


def test_the_due_time_is_written_down_so_a_reboot_can_rearm():
    src = _read("app/src/main/kotlin/dev/stick/app/a11y/Alarms.kt")
    assert "Prefs.setText(c, KEY_AT" in src, "the armed time is not persisted"
    boot = _read("app/src/main/kotlin/dev/stick/app/a11y/BootReceiver.kt")
    assert "Alarms.rearm" in boot, boot[:200]


def test_the_agent_can_see_the_wake_and_arm_the_next_one():
    src = _read("app/src/main/kotlin/dev/stick/app/a11y/"
                "StickAccessibilityService.kt")
    assert re.search(r'"arm"\s*->', src), "no arm method on the socket"
    # the receiver of the builder lambda is the builder, so the call names the
    # service explicitly; either spelling is the same call
    assert re.search(r"Alarms\.report\(this(@StickAccessibilityService)?\)", src), \
        "ping does not report the wake"
    recv = _read("app/src/main/kotlin/dev/stick/app/a11y/AlarmReceiver.kt")
    assert "Alarms.record(c)" in recv, "a fire is not recorded"
    # recorded before anything that can fail, so a fire is never invisible
    assert recv.index("Alarms.record(c)") < recv.index("KeepAliveService.start")
    # and the due time of that fire is kept before rearm clears it, or the
    # outcome would be read off the next wake and read "missed"
    alarms = _read("app/src/main/kotlin/dev/stick/app/a11y/Alarms.kt")
    assert ("Prefs.setText(c, KEY_DUE, Prefs.text(c, KEY_AT))"
            in alarms), "the due time of the last fire is not kept"
    assert alarms.index("Prefs.setText(c, KEY_DUE") < alarms.index(
        "Prefs.setText(c, KEY_FIRED"), "the due time is kept after the fire"
    assert "armedFor = Prefs.text(c, KEY_DUE)" in alarms, \
        "the report reads the armed time, not the time that fire was due for"


def test_the_decisions_live_in_the_testable_module():
    """The pure half is in core, next to the tests that run in CI, not buried
    in an Android class that only a phone can exercise."""
    core = _read("core/src/main/kotlin/dev/stick/core/AlarmPlan.kt")
    assert "fun next(" in core and "fun outcome(" in core, core[:200]
    tests = _read("core/src/test/kotlin/dev/stick/core/AlarmPlanTest.kt")
    assert "class AlarmPlanTest" in tests, tests[:200]
