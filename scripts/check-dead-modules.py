#!/usr/bin/env python3
"""Fail when a production module is never imported by code or tests.

Modules reached only through process entrypoints (``python -m``) must be
listed in ``ALLOWLIST`` with the reason they are alive.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ALLOWLIST = {
    # Process entrypoint: docker-compose runs `python -m control_api.worker_main`.
    "control_api.worker_main",
}


def production_modules() -> dict[str, Path]:
    modules: dict[str, Path] = {}
    for path in (ROOT / "packages").rglob("*.py"):
        relative = path.relative_to(ROOT / "packages").with_suffix("")
        parts = list(relative.parts)
        if "tests" in parts or parts[-1] == "__init__":
            continue
        if len(parts) >= 2 and parts[0] == parts[1]:
            parts = [parts[0]] + parts[2:]
        modules[".".join(parts)] = path
    return modules


def source_files() -> list[Path]:
    files = list((ROOT / "packages").rglob("*.py"))
    files += list((ROOT / "apps").rglob("*.py"))
    files += list((ROOT / "scripts").glob("*.py"))
    files += list((ROOT / "tests").rglob("*.py"))
    files += list((ROOT / "evals").rglob("*.py"))
    return files


def imported_names(path: Path) -> set[str]:
    names: set[str] = set()
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (SyntaxError, UnicodeDecodeError):
        return names
    package: list[str] = []
    try:
        relative = path.relative_to(ROOT / "packages")
    except ValueError:
        relative = None
    if relative is not None:
        parts = list(relative.with_suffix("").parts[:-1])
        if len(parts) >= 2 and parts[0] == parts[1]:
            parts = [parts[0]] + parts[2:]
        package = parts
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level and package:
                base = package[: len(package) - node.level + 1]
                module = ".".join(base + ([node.module] if node.module else []))
            else:
                module = node.module or ""
            if not module:
                continue
            names.add(module)
            names.update(f"{module}.{alias.name}" for alias in node.names)
    return names


def main() -> int:
    imported: set[str] = set()
    for path in source_files():
        imported |= imported_names(path)
    dead = [
        name
        for name in sorted(production_modules())
        if name not in ALLOWLIST
        and not any(
            reference == name or reference.startswith(name + ".")
            for reference in imported
        )
    ]
    if dead:
        print("Unimported production modules:", file=sys.stderr)
        for name in dead:
            print(f"  {name}", file=sys.stderr)
        return 1
    print("Dead-module check passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
