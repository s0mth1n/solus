"""The app-side half of B18/B19 (12-19), checked where it can be checked.

The decision (only the OS saying yes reads as exempt, unknown is never
exempt) lives in android/core DozeExemption with JUnit tests. This file pins
the wiring around it, which is the part that rots silently: the permission the
system dialog needs, the OS call being made fresh rather than cached, the ping
carrying the answer to the agent, and the Services screen offering the grant
only behind a button.

A wiring check is not a behaviour test: it cannot tell whether Doze still
blocks the socket. Only the owner's phone can (see docs/ANDROID-BUILD.md).
"""
import os
import re
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
ANDROID = os.path.join(os.path.dirname(os.path.dirname(HERE)), "android")
APP = os.path.join(ANDROID, "app", "src", "main")
KT = os.path.join("app", "src", "main", "kotlin", "dev", "stick", "app")
NS = "{http://schemas.android.com/apk/res/android}"


def _read(rel):
    with open(os.path.join(ANDROID, rel), encoding="utf-8") as f:
        return f.read()


def _code(rel):
    # comments out, so a sentence that mentions a call is not the call
    src = _read(rel)
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"//[^\n]*", "", src)


def test_the_manifest_asks_for_the_exemption_permission():
    root = ET.parse(os.path.join(APP, "AndroidManifest.xml")).getroot()
    perms = {p.get(NS + "name") for p in root.findall("uses-permission")}
    assert "android.permission.REQUEST_IGNORE_BATTERY_OPTIMIZATIONS" in perms, perms


def test_the_state_is_read_from_the_os_each_time_and_never_kept():
    src = _code(os.path.join(KT, "a11y", "Doze.kt"))
    assert "isIgnoringBatteryOptimizations(" in src, src
    # B19 was a true that outlived the grant: no stored field may hold the answer
    assert not re.search(r"^\s*(private\s+)?(@Volatile\s+)?var\b", src, re.M), src
    assert "DozeExemption.of(" in src, src
    # the direct request first, then the settings list as the fallback
    i = src.find("ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS")
    j = src.find("ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS")
    assert 0 <= i and 0 <= j, src


def test_the_ping_carries_the_os_answer_and_omits_unknown():
    src = _code(os.path.join(KT, "a11y", "SolusAccessibilityService.kt"))
    ping = src[src.find('"ping" ->'):src.find('"arm" ->')]
    assert "battery_exempt" in ping, ping
    # reportValue is null for unknown, and ?.let drops the key then
    assert re.search(r"DozeExemption\.reportValue\(\s*Doze\.state\(", ping), ping
    assert "?.let" in ping, ping


def test_the_services_screen_shows_the_state_and_asks_only_on_tap():
    src = _code(os.path.join(KT, "Screens.kt"))
    body = src[src.find("fun ServicesScreen"):src.find("private val keyNames")]
    assert "Doze.state(ctx)" in body, body
    assert "DozeExemption.label(" in body and "DozeExemption.offerRequest(" in body
    # the request is fired from the button's click, never from an effect
    assert "Doze.open(" in body, body
    for eff in re.finditer(r"LaunchedEffect\([^)]*\)\s*\{", body):
        block = body[eff.end():eff.end() + 400]
        assert "Doze.open" not in block and "dozeAsk" not in block, block
