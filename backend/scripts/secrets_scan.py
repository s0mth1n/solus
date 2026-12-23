#!/usr/bin/env python3
"""Pre-publish secrets scan (S8 second half).

Scans every tracked file for credential shapes (the same patterns the
runtime redactor uses) plus the exact values in a private env file, so a
real key is caught even when its shape is unusual. A finding blocks the
publish; a clean run prints the report the publish step cites.

    python3 scripts/secrets_scan.py                 # scan the repo
    python3 scripts/secrets_scan.py --env-file /etc/solus/solus.env
    python3 scripts/secrets_scan.py --dir PATH      # scan another tree

Exit 0 = clean, 1 = findings, 2 = could not check: there was no file to
read, or the private env file the scan hunts for could not be read. A scan
that read nothing is not a clean tree, and "clean" is the answer a publish
step cites. The report NEVER prints a matched value: file, line number and
the pattern label only.
"""
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
sys.path.insert(0, BACKEND)

#: the third outcome, shared by every check in this tree: not 0 (nothing to
#: report) and not 1 (a finding), but "I could not look".
COULD_NOT_CHECK = 2

from stick.redact import _PEM_BEGIN  # noqa: E402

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


def _literals(env_file: str | None) -> list | None:
    """Exact values from a private env file: KEY=VALUE lines, values of
    8+ chars, each one a literal to hunt. The env file itself is never
    scanned (it is private local config, outside git).

    None means the file could not be read, which is neither a finding nor a
    clean result: the values this pass exists to hunt were never loaded."""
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
        # NOT A FINDING AND NOT A PASS: the exact values this pass exists to
        # hunt were never read, so "clean" would be a report about nothing.
        print(f"secrets-scan: could not check the env file: {e}",
              file=sys.stderr)
        return None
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


def main() -> int:
    args = sys.argv[1:]
    root = os.path.dirname(BACKEND)
    env_file = None
    if "--dir" in args:
        root = args[args.index("--dir") + 1]
    if "--env-file" in args:
        env_file = args[args.index("--env-file") + 1]
    literals = _literals(env_file)
    if literals is None:
        return COULD_NOT_CHECK
    tracked = _tracked(root)
    if not tracked:
        # A SCAN THAT READ NOTHING IS NOT A CLEAN TREE (12-20). An empty or
        # missing directory used to print "0 files, 0 findings - clean" and
        # exit 0, and that sentence is what the publish step cites.
        print(f"secrets-scan: could not check {root}: it holds no file to "
              "read, so 'clean' would be a report about nothing",
              file=sys.stderr)
        return COULD_NOT_CHECK
    findings = scan(root, literals)
    files = len(tracked)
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
