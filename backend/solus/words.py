"""The sentence an exception carries, without its class name.

One helper rather than one per module, because the rule is the same everywhere
and a copy per file is how one of them quietly keeps the old shape (main
12-16). Every string built from an exception that a person may read - a tool
result the model relays, a /status line, a page's reason, a search note - says
what went wrong, not what kind of object raised. The class name belongs in the
trace, where a reader who wants it can find it.
"""


def words(e: BaseException, limit: int = 200) -> str:
    """What the exception says, or a plain admission when it says nothing."""
    try:
        said = str(e)[:limit].strip()
    except Exception:       # noqa: BLE001 - a bad __str__ never raises here
        said = ""
    return said or "it did not say why"
