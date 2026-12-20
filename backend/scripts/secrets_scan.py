#!/usr/bin/env python3
"""Pre-publish secrets scan (S8 second half).

Scans every tracked file for credential shapes (the same patterns the
runtime redactor uses) plus the exact values in a private env file, so a
real key is caught even when its shape is unusual. A finding blocks the
publish; a clean run prints the report the publish step cites.

    python3 scripts/secrets_scan.py                 # scan the repo
    python3 scripts/secrets_scan.py --env-file /etc/solus/solus.env
    python3 scripts/secrets_scan.py --dir PATH      # scan another tree
    python3 scripts/secrets_scan.py --compare main  # findings against a ref

Exit 0 = clean, 1 = findings. The report NEVER prints a matched value:
file, line number and the pattern label only.
"""
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
sys.path.insert(0, BACKEND)

from solus.redact import _PEM_BEGIN  # noqa: E402

# Scanner-tuned shapes (S8): a publish blocker must be high-signal, so
# these are a strict subset of the runtime redactor's set - prefixed
# vendor shapes, PEM blocks, userinfo and header lines. Generic prose
# patterns (session=..., "the pin is ...") are for chat redaction, not
# for blocking a publish: they match ordinary identifiers.
_SCAN_PATTERNS = [
    ("vendor key", re.compile(
        r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
        r"gsk_[A-Za-z0-9]{20,}|nvapi-[A-Za-z0-9_-]{15,}|"
        r"xox[baprs]-[A-Za-z0-9-]{10,}|AIza[A-Za-z0-9_-]{20,}|"
        r"(?:AKIA|ASIA)[A-Z0-9]{16}|"
        r"(?:sk-ant-|sk-or-v1-|sk-proj-|hf_|glpat-|npm_|shpat_|"
        r"rk_live_|sk_live_|pk_live_|SG\.|ya29\.|dop_v1_|xapp-|"
        r"sq0atp-)[A-Za-z0-9._-]{12,})")),
    ("bare sk-/pk- key", re.compile(
        # a bare key must carry a digit: camelCase identifiers like
        # "skipPartiallyExpanded" never do
        r"\b(?:sk|pk)-(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9_-]{18,}")),
    ("telegram bot token", re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{30,}\b")),
    ("jwt", re.compile(
        r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\."
        r"[A-Za-z0-9_-]{8,}")),
    ("url userinfo", re.compile(
        r"(?i)\b[a-z][a-z0-9+.-]*://[^/\s@\x27\x22:]+:[^/\s@\x27\x22]+@")),
    ("authorization header", re.compile(
        r"(?i)(?:proxy-)?authorization\s*[:=]\s*[\x27\x22]?"
        r"(?:basic|bearer|token)\s+[A-Za-z0-9._~+/=-]{16,}")),
    ("env-style secret", re.compile(
        r"\b[A-Z][A-Z0-9_]*(?:API_?KEY|SECRET|TOKEN|PASSWORD|PASSWD|"
        r"PRIVATE_?KEY|ACCESS_?KEY|CREDENTIALS?)\s*=\s*"
        r"[\x27\x22]?[A-Za-z0-9._~+/=-]{12,}")),
    ("json secret field", re.compile(
        r"(?i)[\x27\x22](?:[a-z0-9_.-]*(?:api[_-]?key|secret|token|"
        r"password|passwd|private[_-]?key|credential)s?)[\x27\x22]\s*:\s*"
        r"[\x27\x22][A-Za-z0-9._~+/=-]{10,}[\x27\x22]")),
]

MAX_FILE = 2_000_000          # bigger files are never sources we publish
_SKIP_EXT = {".pyc", ".png", ".jpg", ".jpeg", ".gif", ".pdf", ".zip",
             ".woff", ".woff2", ".ico"}
# lines that legitimately hold placeholder "keys" (examples, fixtures,
# docs); a per-line marker also allows a deliberate fixture
_ALLOW = re.compile(r"(?i)(example|sample|fixture|placeholder|changeme"
                    r"|your-|xxx+|<[a-z-]+>|fake|dummy|\{\{|"
                    r"secretscan:allow)")


def _literals(env_file: str | None) -> list:
    """Exact values from a private env file: KEY=VALUE lines, values of
    8+ chars, each one a literal to hunt. The env file itself is never
    scanned (it is private local config, outside git)."""
    out = []
    if not env_file:
        return out
    try:
        with open(env_file) as f:
            for ln in f:
                ln = ln.strip()
                if not ln or ln.startswith("#") or "=" not in ln:
                    continue
                v = ln.split("=", 1)[1].strip().strip("'\"")
                if len(v) >= 8:
                    out.append(v)
    except OSError as e:
        print(f"secrets-scan: cannot read env file: {e}")
        sys.exit(1)
    return out


def _tracked(root: str) -> list:
    try:
        out = subprocess.run(["git", "-C", root, "ls-files"],
                             capture_output=True, text=True, check=True)
        return [os.path.join(root, p) for p in out.stdout.splitlines()]
    except (subprocess.CalledProcessError, FileNotFoundError):
        # not a git repo: walk the tree
        files = []
        for base, dirs, names in os.walk(root):
            dirs[:] = [d for d in dirs if d not in
                       (".git", "__pycache__", "node_modules", "venv")]
            files += [os.path.join(base, n) for n in names]
        return files


def scan(root: str, literals: list) -> list:
    """Findings as (path, line_no, label); values are never kept."""
    findings = []
    for path in _tracked(root):
        ext = os.path.splitext(path)[1].lower()
        if ext in _SKIP_EXT:
            continue
        try:
            if os.path.getsize(path) > MAX_FILE:
                continue
            with open(path, errors="replace") as f:
                lines = f.readlines()
        except OSError:
            continue
        for i, ln in enumerate(lines, 1):
            if _ALLOW.search(ln):
                continue
            if _PEM_BEGIN.search(ln):
                findings.append((path, i, "private-key block"))
                continue
            for lit in literals:
                if lit in ln:
                    findings.append((path, i, "env-file secret value"))
                    break
            else:
                for label, p in _SCAN_PATTERNS:
                    if p.search(ln):
                        findings.append((path, i, label))
                        break
    return findings


def _scan_ref(ref: str, literals) -> set:
    """The findings at a git ref, as path:line:label, scanned in a throwaway
    worktree so the comparison is the same scan and not a second opinion."""
    import tempfile
    root = os.path.dirname(BACKEND)
    tmp = tempfile.mkdtemp(prefix="secrets-scan-")
    try:
        subprocess.run(["git", "-C", root, "worktree", "add", "-q", "--detach",
                        tmp, ref], check=True, capture_output=True)
        return {(os.path.relpath(p, tmp), ln, lab) for p, ln, lab in scan(tmp, literals)}
    except subprocess.CalledProcessError:
        return set()
    finally:
        subprocess.run(["git", "-C", root, "worktree", "remove", "--force", tmp],
                       capture_output=True)


def main() -> int:
    args = sys.argv[1:]
    root = os.path.dirname(BACKEND)
    env_file = None
    compare = None
    if "--dir" in args:
        root = args[args.index("--dir") + 1]
    if "--env-file" in args:
        env_file = args[args.index("--env-file") + 1]
    if "--compare" in args:
        compare = args[args.index("--compare") + 1]
    literals = _literals(env_file)
    findings = scan(root, literals)
    files = len(_tracked(root))
    if compare:
        # A COUNT ON A BRANCH ONLY MEANS SOMETHING AGAINST THE COUNT ON MAIN
        # (12-20). The fixtures carry fake keys on purpose, so a branch that
        # adds none still reports the same N findings as main; the question a
        # Ready block needs answered is whether this branch added any.
        base = _scan_ref(compare, literals)
        mine = {(os.path.relpath(p, root), ln, lab) for p, ln, lab in findings}
        new = sorted(mine - base)
        if new:
            print(f"secrets-scan: {len(findings)} finding(s) in {files} files - "
                  f"{len(new)} NEW against {compare}")
            for path, line, label in new[:50]:
                print(f"  {path}:{line}: {label}")
            return 1
        print(f"secrets-scan: {len(findings)} finding(s) in {files} files - "
              f"same as {compare} ({len(base)}), none from this branch")
        return 0
    if findings:
        print(f"secrets-scan: {len(findings)} finding(s) in {files} "
              f"files - publish BLOCKED")
        for path, line, label in findings[:50]:
            print(f"  {os.path.relpath(path, root)}:{line}: {label}")
        return 1
    print(f"secrets-scan: {files} files, 0 findings "
          f"({len(literals)} env literal(s) checked) - clean")
    return 0


if __name__ == "__main__":
    sys.exit(main())
