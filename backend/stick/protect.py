"""Files a worker must not write, and shell commands that name them.

Config, credentials and anything the agent trusts at start-up (the MCP
server list, tokens, databases, the stop flag) are changed by the owner,
not by a task. write_file refuses them. A shell command that names one, or
uses a glob that could expand to one, always asks the owner.

This is a speed bump for honest mistakes and prompt-injected tasks, not a
guarantee: a shell can build a path in ways no text check sees (variables,
encodings, scripts). The hash pin on mcp.json is the real backstop for the
one file that starts programs."""
import fnmatch
import re

_NAME = re.compile(
    r"(?i)^(mcp\.json|config\.(json|ya?ml)|\.env(\..+)?|arc_token|app_token|"
    r"authorized_keys|estop|\.git(config|credentials|-credentials)?|"
    r"(token|tokens|secret|secrets|credentials?|passwords?|passwd)"
    r"(\.(json|txt|ya?ml|ini|conf|cfg|env))?|"
    r".*_(token|secret)(\.json)?|"
    r".*\.(db|sqlite3?|pem|p12)|"
    r"(id_rsa|id_ed25519|id_ecdsa|privkey|private|server)\.?(key|pem)?|"
    # files a later test/build run would execute
    r"package(-lock)?\.json|conftest\.py|pytest\.ini|tox\.ini|setup\.(cfg|py)|"
    r"pyproject\.toml|makefile|sitecustomize\.py|\.pre-commit-config\.ya?ml|"
    r"\.npmrc|\.envrc|\.gitmodules|\.gitattributes|noxfile\.py|pipfile)$")

# names a glob is tested against: if it could match one, it asks
_SAMPLES = ["mcp.json", "config.json", "config.yaml", ".env", ".env.local",
            "arc_token", "app_token", "estop", "authorized_keys",
            "token", "secret", "credentials", "password", "tokens.json",
            "x_token", "x_secret", "stick.db", "store.sqlite", "cert.pem",
            "id_rsa", "id_ed25519"]
_GLOB = re.compile(r"[*?\[]")


def _base(path: str) -> str:
    return re.split(r"[/\\]", (path or "").strip().rstrip("/\\"))[-1]


def is_protected_path(path: str) -> bool:
    b = _base(path)
    if b and _NAME.match(b):
        return True
    # anything inside a .git directory (hooks run code)
    return any(p.lower() in (".git", ".husky", ".githooks")
               for p in re.split(r"[/\\]", path or ""))


def _glob_could_match(tok: str) -> bool:
    b = _base(tok)
    if not _GLOB.search(b):
        return False
    try:
        rx = re.compile(fnmatch.translate(b), re.I)
    except re.error:
        return True
    return any(rx.match(n) for n in _SAMPLES)


def shell_mentions_protected(cmd: str) -> bool:
    for tok in re.split(r"[\s'\"=;|&<>()`$,]+", cmd or ""):
        if tok and (is_protected_path(tok) or _glob_could_match(tok)):
            return True
    return False
