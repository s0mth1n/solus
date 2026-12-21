"""Which tests should run when these files change.

The gate step nobody should have to remember: given the files a branch
changes, print the test files that import the modules they touch, directly or
through the package's own import graph.

Why this exists (12-18): a change to the empty-answer path landed with only
the four empty-answer test files run, and tests/test_wa_voice_backstop.py -
which imports the same module and pins the sentence that path emits - was
never run, so main carried a stale assertion for hours. Careful reading does
not fix that; a mechanical step does.

usage:
  python scripts/tests_for_changes.py --since <sha>      # what the last commit touched
  python scripts/tests_for_changes.py solus/agent.py ... # explicit files

Prints one test file per line, sorted, and exits 1 when a changed module has
no test file importing it (a change nothing covers is worth seeing).

Exits 2 when it could not answer: no argument said what changed, or git could
not read the range it was given. "No package modules changed" about a commit
that does not resolve is the same sentence as "nothing to run", and it is
the one a reader acts on by running nothing.
"""
import ast
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
PKG = os.path.join(BACKEND, "solus")
TESTS = os.path.join(BACKEND, "tests")

#: the third outcome, shared by every check in this tree: not 0 (nothing to
#: report) and not 1 (a change with no test), but "I could not look".
COULD_NOT_CHECK = 2


def module_name(path):
    base = os.path.basename(path)
    return base[:-3] if base.endswith(".py") else base


def imports_of(path):
    """The package modules this file imports, by bare module name."""
    try:
        tree = ast.parse(open(path, encoding="utf-8").read())
    except (OSError, SyntaxError):
        return set()
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                parts = a.name.split(".")
                if parts[0] == "solus" and len(parts) > 1:
                    out.add(parts[1])
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            parts = mod.split(".")
            if parts[0] == "solus" and len(parts) > 1:
                out.add(parts[1])
            elif mod in ("solus", "") or node.level:
                for a in node.names:
                    out.add(a.name)
    return out


def package_graph():
    graph = {}
    for name in os.listdir(PKG):
        if name.endswith(".py"):
            graph[module_name(name)] = imports_of(os.path.join(PKG, name))
    return graph


def closure(seeds, graph):
    """Seeds plus everything that imports them, transitively."""
    seen = set(seeds)
    changed = True
    while changed:
        changed = False
        for mod, deps in graph.items():
            if mod in seen:
                continue
            if deps & seen:
                seen.add(mod)
                changed = True
    return seen


def test_files():
    """Each test file's own imports, including the test helpers it leans on.

    THE HELPERS MATTER (12-18): tests/test_wa_voice_backstop.py imports
    test_core, and test_core imports solus.agent - so a tool that only looked
    at `solus.*` lines in the test file would miss the very file that went
    stale this morning. Test modules are nodes in the same graph.
    """
    out = {}
    for name in sorted(os.listdir(TESTS)):
        if name.endswith(".py"):
            out[os.path.join("tests", name)] = imports_of(
                os.path.join(TESTS, name))
    return out


def test_helper_graph():
    graph = {}
    for name in sorted(os.listdir(TESTS)):
        if name.endswith(".py"):
            graph[name[:-3]] = imports_of(os.path.join(TESTS, name))
    return graph


def reaches(deps, seeds, helper_graph, depth=6):
    """Whether a test's imports reach a seed, through test helpers too."""
    frontier = set(deps)
    seen = set()
    for _ in range(depth):
        if frontier & seeds:
            return True
        nxt = set()
        for mod in frontier:
            if mod in seen:
                continue
            seen.add(mod)
            nxt |= helper_graph.get(mod, set())
        if not nxt:
            return bool(frontier & seeds)
        frontier = nxt
    return bool(frontier & seeds)


def main(argv):
    changed = []
    if "--since" in argv:
        at = argv.index("--since")
        if at + 1 >= len(argv):
            print("could not check: --since needs a commit to read",
                  file=sys.stderr)
            return COULD_NOT_CHECK
        sha = argv[at + 1]
        # GIT'S EXIT CODE IS THE ANSWER TO "COULD YOU LOOK" (12-20). A sha
        # that does not resolve, or a parent that is not in a shallow clone,
        # used to leave stdout empty - so the tool printed "no package
        # modules changed" and exited 0, which reads as "run no tests".
        res = subprocess.run(
            ["git", "diff", "--name-only", sha + "^", sha],
            cwd=BACKEND, capture_output=True, text=True)
        if res.returncode != 0:
            why = (res.stderr or "").strip().splitlines()
            print(f"could not check: git could not read {sha}^..{sha}"
                  + (f" ({why[-1]})" if why else ""), file=sys.stderr)
            return COULD_NOT_CHECK
        files = res.stdout.split()
        changed = [f[len("backend/"):] if f.startswith("backend/") else f
                   for f in files]
        changed = [f for f in changed if f.startswith("solus/")
                   and f.endswith(".py")]
    else:
        changed = [a for a in argv if a.endswith(".py")]
        if not changed:
            print("could not check: nothing said what changed. Pass --since "
                  "<sha>, or the files this branch touches.", file=sys.stderr)
            return COULD_NOT_CHECK
    seeds = {module_name(os.path.basename(p)) for p in changed}
    if not seeds:
        print("# no package modules changed")
        return 0
    # DIRECT IMPORTERS BY DEFAULT: the reverse-transitive closure through
    # agent.py pulls in most of the suite, which is the number nobody can run
    # and therefore not a gate. --closure asks for the wide figure when a
    # change is deep enough to want it.
    mods = closure(seeds, package_graph()) if "--closure" in argv else seeds
    helpers = test_helper_graph()
    hits = [t for t, deps in test_files().items()
            if (deps & mods) or reaches(deps, mods, helpers)]
    for t in hits:
        print(t)
    # THE SECOND TIER, AND THE ONE THAT CATCHES A STALE ASSERTION: a test
    # that pins a sentence the change moved. It imports the module, so tier
    # one already lists it among hundreds; what singles it out is that it
    # contains a literal this diff added or removed.
    if "--since" in argv:
        sha = argv[argv.index("--since") + 1]
        diff = subprocess.run(["git", "diff", sha + "^", sha],
                              cwd=BACKEND, capture_output=True,
                              text=True).stdout
        lits = set()
        for line in diff.splitlines():
            if not line[:1] in "+-" or line.startswith(("+++", "---")):
                continue
            for lit in re.findall(r'"([^"\\]{12,})"', line):
                lits.add(lit)
        if lits:
            pinned = []
            for name in sorted(os.listdir(TESTS)):
                if not name.endswith(".py"):
                    continue
                try:
                    body = open(os.path.join(TESTS, name),
                                encoding="utf-8").read()
                except OSError:
                    continue
                if any(l in body for l in lits):
                    pinned.append(os.path.join("tests", name))
            if pinned:
                print("# pins a string this change moved:")
                for t in pinned:
                    print(t)
    uncovered = [m for m in seeds
                 if not any(m in deps for deps in test_files().values())]
    if uncovered:
        print("# no test imports: " + ", ".join(sorted(uncovered)))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
