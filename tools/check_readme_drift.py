#!/usr/bin/env python3
"""Verify that generated metrics tables in README.md match studies/*/summary.json."""

from __future__ import annotations

import re
import sys
from pathlib import Path

MARKER_RE = re.compile(
    r"<!-- BEGIN:GENERATED:(?P<name>[a-z0-9_-]+) -->\n(?P<body>.*?)<!-- END:GENERATED:(?P=name) -->",
    re.DOTALL,
)


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    readme_path = root / "README.md"
    if not readme_path.exists():
        print("[DRIFT] Missing README.md")
        return 1

    text = readme_path.read_text(encoding="utf-8")
    matches = list(MARKER_RE.finditer(text))
    if not matches:
        print("README drift check PASSED (no generated blocks registered yet).")
        return 0

    from harness_bench.reporting.readme_blocks import render_readme_blocks

    expected_blocks = render_readme_blocks(root / "studies")
    errors: list[str] = []
    seen: set[str] = set()
    for match in matches:
        name = match.group("name")
        seen.add(name)
        actual = match.group("body").strip()
        expected = expected_blocks.get(name)
        if expected is None:
            errors.append(f"Unknown generated README block: '{name}'")
        elif actual != expected.strip():
            errors.append(
                f"README block '{name}' is out of sync with studies/. Run `harness-bench verify-studies --write-readme`."
            )

    missing = set(expected_blocks) - seen
    for name in sorted(missing):
        errors.append(f"Missing generated README block: '{name}'")

    if errors:
        for err in errors:
            print(f"[DRIFT] {err}")
        return 1

    print(f"README drift check PASSED ({len(seen)} generated block(s) verified).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
