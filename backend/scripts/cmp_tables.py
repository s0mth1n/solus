"""Compare the literal string tables of a port against its upstream file.

Parses both files with ast (no imports, so upstream's own imports cannot fail)
and prints, for every module-level name that is a literal set/frozenset/list/
tuple/dict of strings, the elements upstream has and the port does not.

usage: python cmp_tables.py UPSTREAM.py PORT.py
"""
import ast
import sys


def literal_tables(path):
    src = open(path, encoding="utf-8").read()
    tree = ast.parse(src)
    out = {}
    for node in tree.body:
        name = None
        value = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name, value = node.targets[0].id, node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            name, value = node.target.id, node.value
        if name is None or value is None:
            continue
        items = elements(value)
        if items:
            out[name] = items
    return out


def elements(value):
    """The string members of a literal container, or None if not a literal."""
    if isinstance(value, ast.Call) and value.args and isinstance(value.func, ast.Name) and value.func.id in ("set", "frozenset", "tuple", "list"):
        value = value.args[0]
    if isinstance(value, (ast.Set, ast.List, ast.Tuple)):
        items = []
        for elt in value.elts:
            if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                items.append(elt.value)
            else:
                return None
        return items
    if isinstance(value, ast.Dict):
        items = []
        for k in value.keys:
            if isinstance(k, ast.Constant) and isinstance(k.value, str):
                items.append(k.value)
            else:
                return None
        return items
    return None


def main(up_path, port_path):
    up = literal_tables(up_path)
    port = literal_tables(port_path)
    shared = [n for n in up if n in port]
    print(f"# tables upstream={len(up)} port={len(port)} shared-by-name={len(shared)}")
    for name in shared:
        missing = [x for x in up[name] if x not in port[name]]
        extra = [x for x in port[name] if x not in up[name]]
        if missing or extra:
            print(f"\n== {name}: upstream {len(up[name])} / port {len(port[name])}")
            if missing:
                print("  MISSING from port:", missing)
            if extra:
                print("  added by port:", extra)
    only_up = [n for n in up if n not in port]
    if only_up:
        print("\n# names only upstream (renamed, or dropped with the table):", only_up)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
