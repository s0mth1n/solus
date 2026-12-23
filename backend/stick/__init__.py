"""stick - a tiny personal agent built to run on a phone."""

__version__ = "0.1.0"



def carry_old_env(environ=None) -> list[str]:
    """Move every SOLUS_* setting to its STICK_* name.

    The project was called solus until 12-22, and so were its settings. The
    installer renames them in the env file when it moves an old install; this
    covers an environment it never touched. Each old name moves to its new name
    unless the new one is set (the new one wins), and the old name is removed
    either way, so a shell command the agent starts never inherits a secret
    under a name its scrubber no longer looks for. Returns the names it moved."""
    import os
    env = os.environ if environ is None else environ
    moved = []
    for key in [k for k in env if k.startswith("SOLUS_")]:
        new = "STICK_" + key[len("SOLUS_"):]
        if new not in env:
            env[new] = env[key]
            moved.append(new)
        del env[key]
    return moved


carry_old_env()
