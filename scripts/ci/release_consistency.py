#!/usr/bin/env python3
"""Check that every place that states the version agrees, and that no count is stated.

Versions: plugin.json, both marketplace files, claude_obsidian/__init__.py,
CITATION.cff, the README release badge and the newest dated changelog section.
An "Unreleased" changelog section is fine.

Counts: README.md and docs/ do not say how many skills or agents there are,
because the number goes stale with the next one added. A limit such as
"at most four agents" is fine.

Exit codes:
  0  consistent
  1  at least one mismatch or count
  2  bad arguments
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VERSION = r"(\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?)"
SOURCES = {
    "CHANGELOG.md": re.compile(rf"^## \[{VERSION}\]", re.MULTILINE),
    "CITATION.cff": re.compile(rf"^version: [\"']?{VERSION}[\"']?\s*$", re.MULTILINE),
    "claude_obsidian/__init__.py": re.compile(rf"^__version__ = [\"']{VERSION}[\"']", re.MULTILINE),
}
BADGE = re.compile(rf"badge/release-v{VERSION}-[^>]*?alt=\"Release v{VERSION}\"")
MANIFESTS = (
    ".claude-plugin/plugin.json",
    ".claude-plugin/marketplace.json",
    "config/public-marketplace.json",
)
NUMBER = (
    r"\d+|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|"
    r"fifteen|sixteen|seventeen|eighteen|nineteen|twenty"
)
COUNT = re.compile(
    rf"(?P<limit>\b(?:at most|up to|maximum(?: of)?|no more than|limit of)\s+)?"
    rf"(?<![\w.-])(?:{NUMBER})\s+(?:[a-z-]+\s+){{0,2}}(?:sub-?)?(?:skills|agents)\b",
    re.IGNORECASE,
)


def _read(root: Path, relative: str) -> str:
    try:
        return (root / relative).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return ""


def versions(root: Path) -> dict[str, str | None]:
    """Each place that states the version, with None when none was found."""

    found: dict[str, str | None] = {}
    for relative in MANIFESTS:
        try:
            value = json.loads(_read(root, relative)).get("version")
        except (ValueError, AttributeError):
            value = None
        found[relative] = value if isinstance(value, str) else None
    for relative, pattern in SOURCES.items():
        match = pattern.search(_read(root, relative))
        found[relative] = match.group(1) if match else None
    badge = BADGE.search(_read(root, "README.md"))
    found["README.md badge image"] = badge.group(1) if badge else None
    found["README.md badge text"] = badge.group(2) if badge else None
    return found


def version_findings(root: Path) -> list[str]:
    found = versions(root)
    expected = found[MANIFESTS[0]]
    findings = [f"{place}: no version found" for place, value in found.items() if value is None]
    findings += [
        f"{place}: {value}, but {MANIFESTS[0]} says {expected}"
        for place, value in found.items()
        if value is not None and expected is not None and value != expected
    ]
    return findings


def count_findings(root: Path) -> list[str]:
    findings = []
    for path in [root / "README.md", *sorted((root / "docs").rglob("*.md"))]:
        relative = path.relative_to(root).as_posix()
        text = _read(root, relative)
        for match in COUNT.finditer(text):
            if match.group("limit"):
                continue
            line = text.count("\n", 0, match.start()) + 1
            findings.append(f"{relative}:{line}: states a count: {' '.join(match.group().split())}")
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--root", type=Path, default=ROOT, help="repository (default: this one)")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    if not args.root.is_dir():
        parser.error(f"not a folder: {args.root}")
    findings = version_findings(args.root) + count_findings(args.root)
    for finding in findings:
        print(finding)
    if not findings:
        print(f"Version {versions(args.root)[MANIFESTS[0]]} agrees everywhere; no counts found.")
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
