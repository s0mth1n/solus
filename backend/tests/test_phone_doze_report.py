"""The app's battery optimisation exemption reaches the agent honestly (B18/B19).

Without the device-idle whitelist the app's sockets stop answering in deep Doze
or after a natural screen-off, so whether the app is exempt is something the
agent has to know to explain a phone that went quiet. Older builds reported
battery_exempt:true while the app was not whitelisted (B19). The app now sends
the key only from the OS's own answer read at ping time, true or false, and
leaves it out when it could not ask. These tests pin the agent's side: only a
real JSON true reads as exempt, a real false is said plainly, and anything else
(missing, a string, a number) says nothing rather than guessing.
"""

from tests.test_phone_wake_report import ping


def test_not_exempt_is_said_plainly():
    out = ping({"battery_exempt": False})
    assert out.startswith("ok;"), out
    assert "battery" in out and "not exempt" in out, out


def test_exempt_is_said_only_for_a_real_true():
    out = ping({"battery_exempt": True})
    assert out.startswith("ok;"), out
    assert "exempt" in out and "not exempt" not in out, out


def test_unknown_never_reads_as_exempt():
    # missing, or a value that is not a JSON boolean, is unknown: no claim at all
    for payload in ({}, {"battery_exempt": None}, {"battery_exempt": "true"},
                    {"battery_exempt": 1}, {"battery_exempt": "false"}):
        out = ping(payload)
        assert "exempt" not in out, (payload, out)
        assert out == "ok", (payload, out)


def test_the_doze_note_sits_beside_the_wake_report():
    due = 1765935000000
    out = ping({"alarm_at": due, "alarm_fired_at": due + 12_000,
                "alarm_outcome": "on_time", "alarm_count": 1,
                "battery_exempt": False})
    assert "fired on time" in out and "not exempt" in out, out
