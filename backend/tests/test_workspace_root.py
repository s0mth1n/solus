"""The app's workspace must not be a phone path on a server.

WORKSPACE_DEFAULT was the hardcoded Android path /storage/emulated/0/Solus,
and nothing on a Linux box sets SOLUS_WORKSPACE_ROOT - not the env file, not
the unit, not config.yaml - so on the VPS the app's workspace WAS that path.
The install created it as root:root 755 and the app runs as solus, so neither
the app nor the shell user can write it, and the probe measured that folder
and reported could_not_run (main 12-16).

A default that only makes sense on one platform is the same class as a
hardcoded absolute path in a refusal: it works on the machine it was written
on. And a detector that trusts a plain environment variable is the dangerous
direction, so these tests exercise the REAL detector, not a stub of it.
"""

import os

from solus import shellrun


def _no_android_markers(monkeypatch):
    """A Linux host: no ANDROID_ROOT, no /system files."""
    monkeypatch.delenv("SOLUS_WORKSPACE_ROOT", raising=False)
    monkeypatch.delenv("ANDROID_ROOT", raising=False)
    real = os.path.exists
    monkeypatch.setattr(os.path, "exists",
                        lambda p: False if str(p).startswith("/system") else real(p))


def test_a_linux_host_never_defaults_to_a_phone_path(monkeypatch):
    _no_android_markers(monkeypatch)
    assert shellrun._is_android() is False
    root = shellrun.workspace_root()
    assert not root.startswith("/storage/"), root
    assert root == "/var/lib/solus-work", root


def test_android_root_alone_is_not_android(monkeypatch):
    """The measured hole: ANDROID_ROOT=/system with no build.prop gave the
    phone path on a Linux host."""
    _no_android_markers(monkeypatch)
    monkeypatch.setenv("ANDROID_ROOT", "/system")
    assert shellrun._is_android() is False
    assert shellrun.workspace_root() == "/var/lib/solus-work"


def test_a_real_android_device_keeps_its_own_path(monkeypatch):
    _no_android_markers(monkeypatch)
    monkeypatch.setenv("ANDROID_ROOT", "/system")
    real = os.path.exists
    monkeypatch.setattr(os.path,
                        "exists",
                        lambda p: True if p == "/system/build.prop" else real(p))
    assert shellrun._is_android() is True
    assert shellrun.workspace_root() == "/storage/emulated/0/Solus"


def test_the_setting_still_wins(monkeypatch):
    monkeypatch.setenv("SOLUS_WORKSPACE_ROOT", "/tmp/somewhere-else")
    assert shellrun.workspace_root() == "/tmp/somewhere-else"
