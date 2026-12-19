"""A read that failed, as distinct from a read that found nothing.

THE CLASS THIS EXISTS FOR: a store of some kind that cannot be read, whose
reader answered with the empty value. "Nothing to undo", "no restore point",
"no tasks" - each of those is a claim about the world, and each was made by
code that had not managed to look. The two are told apart here, once, so a
caller can say "I could not read it" instead of "there is none".

The rule for every reader: a FileNotFoundError means the thing genuinely is
not there and the empty answer is true; any other OSError, or a parse failure,
raises this.
"""


class Unreadable(RuntimeError):
    """Something on disk could not be read, so its contents are unknown."""

    def __init__(self, what: str, err: Exception):
        super().__init__(f"{what} could not be read: "
                         f"{type(err).__name__}: {err}")
        self.what = what
