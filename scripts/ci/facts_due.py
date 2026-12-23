#!/usr/bin/env python3
"""List the outside facts whose re-check date has come.

Reads "recheck_by" from config/upstream-references.json and prints Markdown.
Works offline and changes nothing.

Exit codes:
  0  nothing is due
  1  at least one entry is due
  2  the file is missing, broken, or an entry has no valid date
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REFERENCES = ROOT / "config/upstream-references.json"


def due_entries(document: dict, today: date) -> list[tuple[date, str]]:
    """Entries due on or before ``today``, oldest first."""

    due = []
    entries = document["references"] + document["primary_web_sources"]
    if not entries:
        raise ValueError("the file lists no references")
    for entry in entries:
        name = entry.get("repository") or entry["url"]
        try:
            recheck_by = date.fromisoformat(entry["recheck_by"])
        except (KeyError, TypeError, ValueError):
            raise ValueError(f"{name}: recheck_by is not a YYYY-MM-DD date") from None
        if recheck_by <= today:
            due.append((recheck_by, name))
    return sorted(due)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--file", type=Path, default=REFERENCES, help="reference list to read")
    parser.add_argument(
        "--today", type=date.fromisoformat, default=None, help="YYYY-MM-DD (default: today)"
    )
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    today = args.today or date.today()
    try:
        due = due_entries(json.loads(args.file.read_text(encoding="utf-8")), today)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        print(f"facts_due: cannot use {args.file}: {exc}", file=sys.stderr)
        return 2
    if not due:
        print(f"No outside fact is due for a re-check on {today}.")
        return 0
    print(f"These sources in `config/upstream-references.json` were due by {today}.")
    print("Open each one, correct what changed, then set new `checked_on` and `recheck_by` dates.\n")
    for recheck_by, name in due:
        print(f"- [ ] {recheck_by}: `{name}`")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
