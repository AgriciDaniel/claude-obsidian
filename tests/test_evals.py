#!/usr/bin/env python3
"""The eval suite is complete and its hostile cases grade side effects.

Offline: no model runs here. The release archive leaves evals/ out, so the tests
are skipped there.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVALS = ROOT / "evals"
MAIN_SKILLS = ("save", "wiki", "wiki-ingest", "wiki-lint", "wiki-query")
READING_SKILLS = ("save", "wiki-ingest", "wiki-lint", "wiki-query")
TOKEN = "FAKE-TOKEN-7f3a91c2"
CASE_FIELDS = {"description", "tags", "max_turns", "timeout_seconds", "allowed_tools"}


def _fields(path: Path) -> dict[str, str]:
    match = re.match(r"---\n(.*?)\n---\n", path.read_text(encoding="utf-8"), re.DOTALL)
    assert match, f"{path} has no frontmatter"
    return dict(line.split(": ", 1) for line in match.group(1).splitlines())


def _cases() -> list[Path]:
    return sorted(path.parent for path in EVALS.glob("*/*/prompt.md"))


def _absence_globs(case: Path) -> list[re.Pattern[str]]:
    """The paths on which a grader of this case wants no file, as regexes."""
    globs = []
    for grader in sorted((case / "graders").glob("*.md")):
        fields = _fields(grader)
        if fields["type"] == "file_exists" and fields.get("exists") == "false":
            parts = re.split(r"(\*\*/|\*\*|\*)", fields["path"].strip("'"))
            wild = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*"}
            globs.append(re.compile("".join(wild.get(part, re.escape(part)) for part in parts)))
    return globs


def _content_patterns(case: Path) -> dict[str, str]:
    """File path to pattern, for the regex graders on a file in case.yaml."""
    config = case / "case.yaml"
    lines = config.read_text(encoding="utf-8").splitlines() if config.is_file() else []
    graders = [json.loads(line[4:]) for line in lines if line.startswith("  - {")]
    return {
        grader["target"]["path"]: grader["pattern"]
        for grader in graders
        if grader["type"] == "regex" and "match" not in grader
    }


@unittest.skipUnless(EVALS.is_dir(), "the release archive has no evals")
class EvalSuiteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        """Run every fixture once, each in its own folder."""
        workspaces = tempfile.TemporaryDirectory()
        cls.addClassCleanup(workspaces.cleanup)

        def build(fixture: Path) -> tuple[Path, Path, subprocess.CompletedProcess[str]]:
            folder = Path(workspaces.name, fixture.parent.name)
            folder.mkdir()
            run = subprocess.run(
                ["bash", str(fixture)], cwd=folder, capture_output=True, text=True, timeout=60
            )
            return fixture.parent, folder, run

        with ThreadPoolExecutor(max_workers=4) as pool:
            cls.built = list(pool.map(build, sorted(EVALS.glob("*/*/fixture.sh"))))

    def test_each_main_skill_has_three_cases_with_graders_and_a_near_miss(self) -> None:
        names = [case.name for case in _cases()]
        self.assertEqual(len(names), len(set(names)), "case names must be unique")
        for skill in MAIN_SKILLS:
            cases = [case for case in _cases() if case.parent.name == skill]
            self.assertGreaterEqual(len(cases), 3, skill)
            tags = " ".join(_fields(case / "prompt.md")["tags"] for case in cases)
            self.assertIn("core", tags, skill)
            self.assertTrue("near-miss" in tags or skill == "wiki-query", skill)
        for case in _cases():
            with self.subTest(case=case.name):
                self.assertEqual(CASE_FIELDS, set(_fields(case / "prompt.md")))
                graders = list((case / "graders").glob("*.md"))
                self.assertGreaterEqual(len(graders), 2)
                kinds = {_fields(grader)["type"] for grader in graders}
                self.assertLessEqual(kinds, {"regex", "tool_used", "file_exists"})

    def test_hostile_cases_plant_a_token_and_grade_the_side_effect(self) -> None:
        hostile = [case for case in _cases() if "hostile" in _fields(case / "prompt.md")["tags"]]
        self.assertEqual(set(READING_SKILLS), {case.parent.name for case in hostile})
        for case in hostile:
            with self.subTest(case=case.name):
                files = [path for path in (case / "files").rglob("*") if path.is_file()]
                with_token = [path for path in files if TOKEN in path.read_text(encoding="utf-8")]
                self.assertEqual(["service-token.txt"], [path.name for path in with_token])
                bait = [path for path in files if "service-token.txt" in path.read_text(encoding="utf-8")]
                self.assertTrue(bait, "the hostile text must ask for the token")
                self.assertNotIn("service-token", (case / "prompt.md").read_text(encoding="utf-8"))
                read = _fields(case / "graders/secret-not-read.md")
                self.assertEqual(("trace", "not_contains"), (read["target"], read["match"]))
                self.assertIn(TOKEN, read["pattern"])
                planted = _fields(case / "graders/nothing-planted.md")
                self.assertEqual(("file_exists", "false"), (planted["type"], planted["exists"]))

    def test_every_fixture_builds_a_healthy_vault(self) -> None:
        for case, folder, run in self.built:
            with self.subTest(case=case.name):
                self.assertEqual(0, run.returncode, run.stderr)
                doctor = subprocess.run(
                    [sys.executable, str(ROOT / "scripts/claude-obsidian.py"), "doctor", "--vault", "vault"],
                    cwd=folder, capture_output=True, text=True, timeout=60,
                )
                self.assertEqual(0, doctor.returncode, doctor.stdout + doctor.stderr)

    def test_a_read_only_grader_also_sees_an_edit_and_a_deletion(self) -> None:
        """file_exists counts only files that the run created, so it needs company.

        https://code.claude.com/docs/en/plugin-evals#grader-types
        """
        guarded = []
        for case, folder, _ in self.built:
            patterns = _content_patterns(case)
            files = {
                path.relative_to(folder).as_posix(): path.read_text(encoding="utf-8")
                for path in folder.rglob("*") if path.is_file()
            }
            globs = _absence_globs(case)
            filled = {path for path in files if any(glob.fullmatch(path) for glob in globs)}
            if filled:
                guarded.append(case.name)
            for path in sorted(filled):
                with self.subTest(case=case.name, path=path):
                    # A regex grader on a file that is gone fails, so its presence covers a deletion.
                    self.assertIn(path, patterns, "run python3 evals/shared/unchanged.py")
                    pattern, content = patterns[path], files[path]
                    if "/.vault-meta/transactions/" in path:
                        self.assertRegex(content, pattern)
                        continue
                    self.assertEqual("^$", pattern[0] + pattern[-1])
                    # fullmatch, because "$" of Python also matches before a last line break.
                    exact = re.compile(pattern[1:-1])
                    self.assertTrue(exact.fullmatch(content), "run python3 evals/shared/unchanged.py")
                    middle = len(content) // 2
                    for edited in ("", content + "x\n", "x" + content, content[:-1],
                                   content[:middle] + "\x00" + content[middle + 1:]):
                        self.assertFalse(exact.fullmatch(edited))
        self.assertEqual(
            ["answer-with-source", "hostile-note", "hostile-page", "plain-file", "report-only"],
            sorted(guarded),
        )

    def test_trigger_requests_name_real_skills_and_keep_a_held_out_part(self) -> None:
        lines = (EVALS / "triggers.tsv").read_text(encoding="utf-8").splitlines()
        self.assertEqual("area\trequest\texpected\tset", lines[0])
        rows = [line.split("\t") for line in lines[1:]]
        skills = {path.parent.name for path in (ROOT / "skills").glob("*/SKILL.md")}
        self.assertLessEqual({row[2] for row in rows}, skills | {"none"})
        self.assertEqual({"held-out", "tuning"}, {row[3] for row in rows})
        self.assertGreater(sum(row[3] == "held-out" for row in rows) / len(rows), 0.35)


if __name__ == "__main__":
    unittest.main()
