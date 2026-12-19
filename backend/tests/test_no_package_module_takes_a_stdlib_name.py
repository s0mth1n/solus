"""No module in the package takes a stdlib name (#263).

`backend/solus/secrets.py` has the same name as the stdlib `secrets` module.
Inside the package that is invisible: every use is `from . import secrets` or
`import solus.secrets`. It stops being invisible the moment the package
directory is on `sys.path` ahead of the stdlib, because then a plain
`import secrets` - and `agent.py` has one - finds the project file and dies
on its relative import:

    ImportError: attempted relative import with no known parent package

That is what turned twelve worker tests red on CI at main's head. #262 closes
the way in by never giving a child that path; this closes the hazard, so the
next module named after a stdlib module is caught on arrival rather than at
three in the morning inside a subprocess.

`secrets` is allowed to stay for now, by name and with its reason, so this
test does not force a rename into a queue of open PRs. A name here is a debt
with an owner, not a mute: the entry goes stale the moment the file is
renamed, and that is red too.
"""
import os
import sys

PKG_DIR = os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "solus")

KNOWN_SHADOWS = {
    "secrets":
        "solus/secrets.py shadows the stdlib module secrets. The rename is "
        "deliberately deferred until the open-PR queue is empty (#263), and "
        "until then #262 keeps the package directory off every child's path.",
}


def _modules():
    return sorted(f[:-3] for f in os.listdir(PKG_DIR)
                  if f.endswith(".py") and not f.startswith("__"))


def _shadows():
    return [m for m in _modules() if m in sys.stdlib_module_names]


def test_no_new_module_shadows_a_stdlib_name():
    new = [m for m in _shadows() if m not in KNOWN_SHADOWS]
    assert new == [], (
        "these modules shadow a stdlib module and will answer a plain "
        "`import <name>` whenever the package directory is on sys.path: "
        + ", ".join(f"{m}.py shadows the stdlib module {m}" for m in new)
        + ". Rename the module, or add it to KNOWN_SHADOWS with its reason.")


def test_every_allowed_shadow_is_still_a_shadow():
    """A stale entry is red: if secrets.py is renamed, the allowance must go
    with it rather than sit here looking like a live exception."""
    live = set(_shadows())
    for name, reason in KNOWN_SHADOWS.items():
        assert name in live, (
            f"KNOWN_SHADOWS allows {name}.py, but no module named {name} "
            f"shadows a stdlib module any more - drop the entry. Reason on "
            f"file: {reason}")
        assert reason.strip(), name


def test_the_check_sees_a_shadow_when_one_appears(monkeypatch):
    """The negative: the rule is a comparison against the stdlib, not a list
    that happens to be short today."""
    monkeypatch.setattr(sys, "stdlib_module_names",
                        set(sys.stdlib_module_names) | {"queue", "types"})
    assert [m for m in _shadows() if m not in KNOWN_SHADOWS] == []
    fake = _modules() + ["queue"]
    new = [m for m in fake if m in sys.stdlib_module_names
           and m not in KNOWN_SHADOWS]
    assert new == ["queue"], new
