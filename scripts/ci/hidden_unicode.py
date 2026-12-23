#!/usr/bin/env python3
"""Fail when a file holds invisible Unicode that can hide text from a reader.

Reads every file Git tracks, plus new files Git does not ignore. It looks for
bidirectional controls, zero-width characters, blank letters, tag characters and
variation selectors, in file names too. U+FE0F is allowed: emoji need it.

Allow file: one "path U+XXXX" entry per line; lines that start with # are notes.

Exit codes:
  0  nothing hidden
  1  at least one hit
  2  bad arguments, not a Git checkout, or no text files to read
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ALLOW_FILE = Path(__file__).resolve().with_name("hidden_unicode_allow.txt")
HIDDEN = re.compile(
    "[\u00ad\u034f\u061c\u115f\u1160\u180e\u200b-\u200f\u202a-\u202e\u2060-\u206f\u2800\u3164"
    "\ufe00-\ufe0e\ufeff\uffa0\U000e0000-\U000e0fff]"
)
TEXT_SUFFIXES = frozenset(
    ".base .canvas .cff .css .html .js .json .md .py .sh .svg .toml .txt .yaml .yml".split()
)


def codes(text: str) -> list[str]:
    """The distinct hidden characters in ``text``, written as U+XXXX."""

    return sorted({f"U+{ord(char):04X}" for char in HIDDEN.findall(text)})


def tracked_files(root: Path) -> list[str]:
    listing = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        capture_output=True,
        check=True,
    ).stdout
    return sorted({name for name in listing.decode("utf-8", "surrogateescape").split("\0") if name})


def read_allow(path: Path) -> set[str]:
    lines = (line.strip() for line in path.read_text(encoding="utf-8").splitlines())
    return {line for line in lines if line and not line.startswith("#")}


def scan(root: Path, allowed: set[str]) -> tuple[list[str], int, int]:
    """Return the hits, the number of files read and the number of binary files."""

    hits: list[str] = []
    read = binary = 0
    for name in tracked_files(root):
        shown = ascii(name)[1:-1]
        hits += [f"{shown}: {code} in the file name" for code in codes(name)]
        path = root / name
        if path.is_symlink() or not path.is_file():
            continue
        data = path.read_bytes()
        if b"\0" in data:
            binary += 1
            if path.suffix.lower() in TEXT_SUFFIXES:
                hits.append(f"{shown}: NUL byte in a text file, so it cannot be checked")
            continue
        read += 1
        # One bad byte must not take a file out of the check.
        for number, line in enumerate(data.decode("utf-8", "replace").split("\n"), 1):
            hits += [
                f"{shown}:{number}: {code}"
                for code in codes(line)
                if f"{name} {code}" not in allowed
            ]
    return hits, read, binary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("root", nargs="?", type=Path, default=ROOT, help="Git checkout (default: this one)")
    parser.add_argument("--allow", type=Path, default=ALLOW_FILE, help="allow file")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        hits, read, binary = scan(args.root, read_allow(args.allow))
    except (OSError, UnicodeError, subprocess.CalledProcessError) as exc:
        print(f"hidden_unicode: {exc}", file=sys.stderr)
        return 2
    if not read:
        print("hidden_unicode: no text files found", file=sys.stderr)
        return 2
    for hit in hits:
        print(hit)
    print(f"Read {read} text files, skipped {binary} binary files, {len(hits)} hits.")
    return 1 if hits else 0


if __name__ == "__main__":
    raise SystemExit(main())
