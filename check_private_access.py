"""
check_private_access.py — flag any access to private ("_name") fields of
objects that are NOT our own agent. (Group 12 tool; NOT submitted.)

    python check_private_access.py group12.py

Allowed:   self._collect_slots(...)   (our own helper method)
Flagged:   vessel._schedule, self._fleet, trade._anything
"""

import ast
import sys


def own_private_names(tree):
    """Names starting with '_' that OUR class defines (methods or self.x = ...)."""
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name.startswith("_"):
                    names.add(item.name)
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if (isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name)
                        and target.value.id == "self" and target.attr.startswith("_")):
                    names.add(target.attr)
    return names


def main(path):
    source = open(path).read()
    tree = ast.parse(source)
    ours = own_private_names(tree)
    problems = []

    for node in ast.walk(tree):
        if not isinstance(node, ast.Attribute):
            continue
        name = node.attr
        if not name.startswith("_") or (name.startswith("__") and name.endswith("__")):
            continue  # public, or a dunder like __init__ / __name__
        on_self = isinstance(node.value, ast.Name) and node.value.id == "self"
        if on_self and name in ours:
            continue  # our own helper
        problems.append((node.lineno, ast.get_source_segment(source, node)))

    banned_imports = {"threading", "multiprocessing", "concurrent", "subprocess", "_thread"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] in banned_imports:
                    problems.append((node.lineno, f"import {alias.name}  (threads/processes are banned)"))
        if isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[0] in banned_imports:
            problems.append((node.lineno, f"from {node.module} import ...  (threads/processes are banned)"))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "print":
            problems.append((node.lineno, "print(...)  (remove before submitting)"))

    if problems:
        print(f"{len(problems)} problem(s) in {path}:")
        for line, text in sorted(problems):
            print(f"  line {line}: {text}")
        sys.exit(1)
    print(f"OK: no private-field access, threads or prints in {path}")
    print(f"(our own private helpers, allowed: {', '.join(sorted(ours)) or 'none'})")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "group12.py")
