#!/usr/bin/env python3
"""Write the graders that compare the files of a fixture after a run.

A `file_exists` grader sees only files that the run created, not an edit or a
deletion of a file that the fixture made. For each case with such a grader and
`exists: false` over a folder the fixture fills, this script builds the fixture
and lists one `regex` grader per file in case.yaml. Its pattern is the whole
content of the file, so any edit fails it, and so does a missing file.

Run it again after a change to a fixture or to the vault template:

    python3 evals/shared/unchanged.py
"""

import json
import re
import subprocess
import tempfile
from pathlib import Path

EVALS = Path(__file__).resolve().parents[1]
# The record of the init command holds the time and a hash of the folder it ran in.
RECORD = "/.vault-meta/transactions/"
NOTE = "# Written by evals/shared/unchanged.py: the files of the fixture, unchanged.\n"


def grader(path: str, content: str) -> str:
    if RECORD in path:
        pattern = '"operation_id": "init-'
    else:
        pattern = "^" + re.sub(r"[\\^$.*+?()\[\]{}|]", r"\\\g<0>", content) + "$"
    entry = {
        "name": f"unchanged {path}",
        "type": "regex",
        "weight": 0.1,
        "target": {"source": "file", "path": path},
        "pattern": pattern,
    }
    return f"  - {json.dumps(entry, ensure_ascii=False)}\n"


def main() -> None:
    for fixture in sorted(EVALS.glob("*/*/fixture.sh")):
        case = fixture.parent
        texts = [path.read_text(encoding="utf-8") for path in sorted((case / "graders").glob("*.md"))]
        folders = [
            re.search(r"^path: '(.+)/\*\*'$", text, re.M)
            for text in texts
            if "\ntype: file_exists\n" in text and "\nexists: false\n" in text
        ]
        with tempfile.TemporaryDirectory() as workspace:
            subprocess.run(["bash", str(fixture)], cwd=workspace, check=True)
            files = sorted(
                path for folder in folders if folder
                for path in Path(workspace, folder[1]).rglob("*") if path.is_file()
            )
            lines = [
                grader(path.relative_to(workspace).as_posix(), path.read_text(encoding="utf-8"))
                for path in files
            ]
        config = case / "case.yaml"
        text = config.read_text(encoding="utf-8").split(NOTE)[0]
        if lines:
            text += NOTE + "graders:\n" + "".join(lines)
        config.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
