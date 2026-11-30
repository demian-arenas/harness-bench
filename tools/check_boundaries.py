#!/usr/bin/env python3
"""AST-based import boundary checker for src/harness_bench."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

PACKAGE = "harness_bench"

ALLOWED_INTERNAL_IMPORTS: dict[str, frozenset[str]] = {
    "domain": frozenset(),
    "schedule": frozenset({"domain"}),
    "ledger": frozenset({"domain"}),
    "dispatch": frozenset({"domain", "schedule", "ledger"}),
    "runners": frozenset({"domain", "ledger", "dispatch"}),
    "stats": frozenset({"domain"}),
    "reporting": frozenset({"domain", "stats"}),
    "fixtures": frozenset({"domain", "schedule", "ledger", "dispatch"}),
    "cli": frozenset(
        {"domain", "schedule", "ledger", "dispatch", "runners", "stats", "reporting", "fixtures"}
    ),
}


def _imported_internal_layers(tree: ast.AST, current_layer: str) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                parts = alias.name.split(".")
                if len(parts) >= 2 and parts[0] == PACKAGE:
                    found.append((node.lineno, parts[1]))
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                parts = node.module.split(".")
                if len(parts) >= 2 and parts[0] == PACKAGE:
                    found.append((node.lineno, parts[1]))
            elif node.level >= 2 and node.module:
                found.append((node.lineno, node.module.split(".")[0]))
            elif node.level >= 2 and node.module is None:
                for alias in node.names:
                    found.append((node.lineno, alias.name.split(".")[0]))
            elif node.level == 1 and node.module is None:
                continue
    return [(line, layer) for line, layer in found if layer != current_layer]


def check_boundaries(src_root: Path) -> list[str]:
    errors: list[str] = []
    pkg_root = src_root / PACKAGE
    if not pkg_root.exists():
        return [f"Missing package directory: {pkg_root}"]

    for py_file in sorted(pkg_root.rglob("*.py")):
        rel = py_file.relative_to(pkg_root)
        if len(rel.parts) < 2:
            continue
        layer = rel.parts[0]
        if layer not in ALLOWED_INTERNAL_IMPORTS:
            errors.append(f"{rel.as_posix()}: unknown top-level subpackage '{layer}'")
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        allowed = ALLOWED_INTERNAL_IMPORTS[layer]
        for lineno, target in _imported_internal_layers(tree, layer):
            if target not in allowed:
                errors.append(
                    f"{rel.as_posix()}:{lineno}: layer '{layer}' cannot import '{target}' "
                    f"(allowed: {sorted(allowed)})"
                )
    return errors


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    errors = check_boundaries(root / "src")
    if errors:
        for err in errors:
            print(f"[BOUNDARY] {err}")
        print(f"Boundary check FAILED: {len(errors)} violation(s).")
        return 1
    print("Boundary check PASSED: 0 violations.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
