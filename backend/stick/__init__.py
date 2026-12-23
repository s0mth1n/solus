"""stick - a tiny personal agent built to run on a phone."""

__version__ = "0.1.0"


def carry_old_env(environ=None) -> list[str]:
    """Read every SOLUS_* setting as its STICK_* name.

    The project was called solus until 12-22. An install made before then has
    SOLUS_* names in its env file, and those keep working: each one is copied
    to its STICK_* name unless that name is already set, so a new name always
    wins. Returns the names it copied."""
    import os
    env = os.environ if environ is None else environ
    copied = []
    for key in [k for k in env if k.startswith("SOLUS_")]:
        new = "STICK_" + key[len("SOLUS_"):]
        if new not in env:
            env[new] = env[key]
            copied.append(new)
    return copied


carry_old_env()
