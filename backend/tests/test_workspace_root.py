"""The app's workspace must not be a phone path on a server.

WORKSPACE_DEFAULT was the hardcoded Android path /storage/emulated/0/Solus,
and nothing on a Linux box sets SOLUS_WORKSPACE_ROOT - not the env file, not
the unit, not config.yaml - so on the VPS the app's workspace WAS that path.
The install created it as root:root 755 and the app runs as solus, so neither
the app nor the shell user can write it, and the probe measured that folder
and reported could_not_run (main 12-16). The old build passed only because the
folder did not exist yet and the probe fell back to a temp directory.

A default that only makes sense on one platform is the same class as a
hardcoded absolute path in a refusal: it works on the machine it was written
on.
"""

from solus import shellrun


def test_a_linux_host_never_defaults_to_a_phone_path(monkeypatch):
    monkeypatch.delenv("SOLUS_WORKSPACE_ROOT", raising=False)
    monkeypatch.delenv("ANDROID_ROOT", raising=False)
    monkeypatch.setattr(shellrun, "_is_android", lambda: False)
    root = shellrun.workspace_root()
    assert not root.startswith("/storage/"), root
    assert root == "/var/lib/solus-work", root


def test_android_keeps_its_own_path(monkeypatch):
    monkeypatch.delenv("SOLUS_WORKSPACE_ROOT", raising=False)
    monkeypatch.setattr(shellrun, "_is_android", lambda: True)
    assert shellrun.workspace_root() == "/storage/emulated/0/Solus"


def test_the_setting_still_wins(monkeypatch):
    monkeypatch.setenv("SOLUS_WORKSPACE_ROOT", "/tmp/somewhere-else")
    assert shellrun.workspace_root() == "/tmp/somewhere-else"
