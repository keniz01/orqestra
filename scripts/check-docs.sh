#!/usr/bin/env bash
set -euo pipefail

root_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root_dir"

python3 - <<'PY'
import re
import sys
from pathlib import Path

root = Path(".")
link_re = re.compile(r"\[[^\]]*\]\(([^)\s]+)(?:#[^)]*)?\)")

markdown_files = sorted(
    p
    for p in list(root.glob("*.md")) + list(root.glob("docs/**/*.md"))
    if ".venv" not in p.parts
)

failures = []

# 1. Every relative markdown link must resolve.
for md in markdown_files:
    text = md.read_text(encoding="utf-8", errors="replace")
    for match in link_re.finditer(text):
        target = match.group(1)
        if target.startswith(("http://", "https://", "mailto:")):
            continue
        if target.startswith("#"):
            continue
        resolved = (md.parent / target).resolve()
        if not resolved.exists():
            line = text[: match.start()].count("\n") + 1
            failures.append(f"broken link: {md}:{line} -> {target}")

# 2. Every docs/ file must be reachable from the documentation index,
#    following relative links. docs/archive/ is exempt (retained snapshots).
seeds = [root / "docs" / "ai-native-platform-index.md", root / "README.md"]
reachable = set()
queue = [p for p in seeds if p.exists()]
while queue:
    current = queue.pop()
    resolved = current.resolve()
    if resolved in reachable:
        continue
    reachable.add(resolved)
    text = current.read_text(encoding="utf-8", errors="replace")
    for match in link_re.finditer(text):
        target = match.group(1)
        if target.startswith(("http://", "https://", "mailto:")):
            continue
        candidate = (current.parent / target).resolve()
        if candidate.suffix == ".md" and candidate.exists():
            queue.append(candidate)

for md in markdown_files:
    if md.parts[:2] == ("docs", "archive"):
        continue
    if md.resolve() not in reachable:
        failures.append(f"unreachable from docs index: {md}")

if failures:
    print("\n".join(failures))
    sys.exit(1)

print(f"docs check OK: {len(markdown_files)} files, all links resolve, all docs reachable")
PY
