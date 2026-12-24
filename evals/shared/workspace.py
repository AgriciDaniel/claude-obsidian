#!/usr/bin/env python3
"""Make a fresh vault in ./vault and copy a case's files into the workspace.

The vault comes from the real `init` command, so a case always uses the layout
of the version under test. Notes in wiki/concepts are linked from the index,
except those whose name starts with "Orphan". The date is fixed: every run starts
from the same files, so a grader can compare them.
"""

import json
import shutil
import subprocess
import sys
from pathlib import Path

CORE = Path(__file__).resolve().parents[2] / "scripts" / "claude-obsidian.py"
EMPTY = "- No concepts indexed yet."
CREATED = "2026-12-01T00:00:00Z"


def core(*arguments: str) -> dict:
    run = subprocess.run(
        [sys.executable, str(CORE), *arguments], stdout=subprocess.PIPE, text=True, check=True
    )
    return json.loads(run.stdout)


def main() -> None:
    files = Path(sys.argv[1])
    plan = core("init", "vault", "--generated-at", CREATED)
    core("init", "vault", "--apply", "--generated-at", CREATED,
         "--approved-plan-sha256", plan["approved_plan_sha256"])
    if files.is_dir():
        shutil.copytree(files, ".", dirs_exist_ok=True)
    index = Path("vault/wiki/index.md")
    notes = sorted(path.stem for path in Path("vault/wiki/concepts").glob("*.md"))
    links = "\n".join(f"- [[{name}]]" for name in notes if not name.startswith("Orphan"))
    if links:
        index.write_text(index.read_text(encoding="utf-8").replace(EMPTY, links), encoding="utf-8")


if __name__ == "__main__":
    main()
