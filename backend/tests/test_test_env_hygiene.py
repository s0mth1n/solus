"""A test states its own environment; it does not inherit one.

Seven test files built a Provider with an api_key_env that nothing in the
file ever set, so they passed because the shell - or a neighbouring test -
happened to carry the variable. On a clean sandbox one of them raised
"AllProvidersDown: all providers unavailable" (verifier 12-11). Same defect
as a ContextVar left set: ambient state a test does not state is ambient
state a test inherits.

Mechanical check, no cleverness: for every api_key_env="X" written in a test
file, that file must also set X, or the name must say it is meant to be
absent (no/none/nope/nokey/missing/unset/bad/wrong/empty/fake-none).
"""
import os
import re

TESTS = os.path.dirname(os.path.abspath(__file__))
KEY_ENV = re.compile(r'api_key_env\s*=\s*"([A-Za-z0-9_]+)"')
INTENTIONALLY_ABSENT = re.compile(r"(?i)(no|none|nope|nokey|missing|unset|bad|"
                                  r"wrong|empty|absent)")


def _test_files():
    for fn in sorted(os.listdir(TESTS)):
        if fn == os.path.basename(__file__):
            continue                      # this file names its own examples
        if fn.endswith(".py") and fn.startswith("test_"):
            yield fn, open(os.path.join(TESTS, fn), encoding="utf-8",
                           errors="ignore").read()


# A key built by concatenation ("K_" + name.upper(), test_chain_window.py) is
# not a key named K_: the literal is only a prefix. Such a file states its
# environment when it writes each provider's key from the provider's own field
# (os.environ.setdefault(p.api_key_env, ...)), and only then (12-19). A literal
# full name in the same file is still checked the plain way.
SETS_FROM_FIELD = re.compile(
    r"(environ\.setdefault|environ\[|setenv)\s*\(?\s*[A-Za-z_][\w.]*"
    r"\.api_key_env\b")


def test_every_provider_key_a_test_names_is_set_in_that_test_file():
    problems = []
    for fn, src in _test_files():
        from_field = SETS_FROM_FIELD.search(src) is not None
        for var in set(KEY_ENV.findall(src)):
            if INTENTIONALLY_ABSENT.search(var):
                continue
            prefix_only = not re.search(
                rf'api_key_env\s*=\s*"{re.escape(var)}"(?!\s*\+)', src)
            if prefix_only and from_field:
                continue
            # the name must appear somewhere OTHER than the api_key_env
            # declaration itself: a setenv call, an environ write, or a
            # list a fixture loops over all count
            rest = KEY_ENV.sub("", src)
            sets = re.search(rf'["\']{re.escape(var)}["\']', rest) is not None
            if not sets:
                problems.append(f"{fn} names api_key_env={var} and never "
                                f"sets it: the test passes only if the "
                                f"environment happens to carry it")
    assert not problems, "\n".join(problems)
