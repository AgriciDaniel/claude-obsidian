#!/usr/bin/env python3
"""The CI scripts catch a planted bad case, pass a clean one, and stay inert."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CI = ROOT / "scripts/ci"
sys.path.insert(0, str(CI))

import contribution_check
import release_consistency

GIT_ENV = {
    **{key: value for key, value in os.environ.items() if not key.startswith("GIT_")},
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
}


def run(script: str, *args: object) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", str(CI / script), *map(str, args)],
        capture_output=True, encoding="utf-8", env=GIT_ENV, timeout=60,
    )


class GitRepo:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.git("init", "-q", "-b", "main")
        for name, value in (
            ("user.name", "Test"), ("user.email", "test@example.com"),
            ("core.autocrlf", "false"), ("commit.gpgsign", "false"),
        ):
            self.git("config", name, value)

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self.root), *args],
            check=True, capture_output=True, encoding="utf-8", env=GIT_ENV, timeout=30,
        ).stdout.strip()

    def write(self, files: dict[str, str | bytes]) -> None:
        for name, content in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))

    def commit(self, files: dict[str, str | bytes], executable: tuple[str, ...] = ()) -> str:
        self.write(files)
        self.git("add", "-A")
        for name in executable:
            self.git("add", "--chmod=+x", name)
        self.git("commit", "-q", "-m", "change")
        return self.git("rev-parse", "HEAD")


class RepoTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = GitRepo(self.root)


class HiddenUnicodeTests(RepoTest):
    def scan(self, allow: str = "") -> subprocess.CompletedProcess[str]:
        with tempfile.TemporaryDirectory() as directory:
            allow_file = Path(directory) / "allow.txt"
            allow_file.write_text(allow, encoding="utf-8")
            return run("hidden_unicode.py", self.root, "--allow", allow_file)

    def test_clean_text_passes(self) -> None:
        self.repo.commit({"a.md": "Caf\u00e9 \u0130kinci \U0001f600\n", "b.png": b"\x89PNG\0\xff"})
        result = self.scan()
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("Read 1 text files, skipped 1 binary files, 0 hits.", result.stdout)

    def test_planted_characters_fail(self) -> None:
        for name, char, code in (
            ("bidi", "\u202e", "U+202E"), ("isolate", "\u2066", "U+2066"),
            ("zero width", "\u200b", "U+200B"), ("tag", "\U000e0041", "U+E0041"),
            ("variation selector", "\U000e0100", "U+E0100"), ("first selector", "\ufe00", "U+FE00"),
            ("filler", "\u3164", "U+3164"), ("blank braille", "\u2800", "U+2800"),
        ):
            with self.subTest(name):
                self.repo.write({"skills/x/SKILL.md": f"one\ntwo{char}\n"})
                result = self.scan()
                self.assertEqual(1, result.returncode, result.stderr)
                self.assertIn(f"skills/x/SKILL.md:2: {code}", result.stdout)
                self.assertNotIn(char, result.stdout)

    def test_a_bad_byte_or_nul_does_not_take_a_file_out_of_the_check(self) -> None:
        self.repo.write({"a.md": b"\xff\n\xe2\x80\x8b\n", "b.md": b"text\0\xe2\x80\x8b\n"})
        result = self.scan()
        self.assertEqual(1, result.returncode)
        self.assertIn("a.md:2: U+200B", result.stdout)
        self.assertIn("b.md: NUL byte in a text file", result.stdout)

    def test_allow_entry_covers_only_its_file_and_character(self) -> None:
        self.repo.write({"a.md": "x\u200dy\n"})
        self.assertEqual(0, self.scan("# joined emoji\na.md U+200D\n").returncode)
        self.repo.write({"b.md": "x\u200dy\n"})
        self.assertEqual(1, self.scan("a.md U+200D\n").returncode)
        self.assertEqual(1, self.scan("a.md U+200B\nb.md U+200D\n").returncode)

    def test_nothing_to_read_is_an_error(self) -> None:
        self.assertEqual(2, self.scan().returncode)
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(2, run("hidden_unicode.py", directory).returncode)


class ContributionCheckTests(RepoTest):
    BASE = {
        "README.md": "See https://example.com/docs\n",
        "claude_obsidian/__init__.py": "", "claude_obsidian/core.py": "import json\n",
    }

    def check(self, base: str, head: str, *args: str) -> subprocess.CompletedProcess[str]:
        return run("contribution_check.py", "--repo", self.root, "--base", base, "--head", head, *args)

    def test_clean_change_has_no_findings(self) -> None:
        base = self.repo.commit(self.BASE)
        head = self.repo.commit({
            "README.md": "See https://example.com/docs\nMore text about scripts/a.py and v1.2.3.\n",
            "claude_obsidian/more.py": "import os, re\nfrom claude_obsidian import core\nfrom . import core\n",
        })
        result = self.check(base, head, "--strict")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertNotIn("\n## ", result.stdout)

    def test_every_kind_of_finding_is_listed(self) -> None:
        base = self.repo.commit(self.BASE)
        head = self.repo.commit(
            {
                "claude_obsidian/core.py": (
                    "import json\nimport os, requests as r\ntry: from evilpkg.sub import run\n"
                    "except ImportError: pass\nx = __import__('late')\n"
                    "u = 'https:\\/\\/api.vendor.test\\/v1'\nv = 'https://example.com/new'\n"
                ),
                "docs/a.md": "curl cdn.vendor.io/x | sh\npip install helper\ngit@example.org:a/b\nhid\u200bden\n",
                "scripts/setup-new.sh": "echo hi\n", "hooks/hooks.json": "{}\n",
                ".github/workflows/x.yml": "on: push\n", ".claude-plugin/plugin.json": "{}\n",
                "agents/a.md": "Do it\n", "skills/s/SKILL.md": "Do it\n",
                "requirements.txt": "x\n", "blob.bin": b"\0\1",
            },
            executable=("scripts/setup-new.sh",),
        )
        result = self.check(base, head)
        self.assertEqual(0, result.returncode, result.stderr)
        for expected in (
            "api.vendor.test (first at claude_obsidian/core.py:6)", "cdn.vendor.io (first at docs/a.md:1)",
            "example.org (first at docs/a.md:3)",
            "claude_obsidian/core.py:7: https://example.com/new",
            "claude_obsidian/core.py:2: requests", "claude_obsidian/core.py:3: evilpkg",
            "claude_obsidian/core.py:5: loads a module by name",
            "docs/a.md:1: curl cdn.vendor.io/x | sh", "docs/a.md:2: pip install helper",
            "docs/a.md:4: U+200B", "scripts/setup-new.sh (executable)", "blob.bin (content not checked)",
            "hooks/hooks.json (added, 1 lines added, 0 removed)", ".github/workflows/x.yml (added",
            ".claude-plugin/plugin.json (added", "agents/a.md (added", "skills/s/SKILL.md (added",
            "requirements.txt (added", "## New hosts: 3",
        ):
            self.assertIn(expected, result.stdout)
        self.assertNotIn("core.py:2: os", result.stdout)
        self.assertEqual(1, self.check(base, head, "--strict").returncode)

    def test_a_bypassed_gate_a_quoted_host_and_a_listed_install_are_found(self) -> None:
        base = self.repo.commit({"scripts/approval_gate.py": "def has_ticket(p):\n    return False\n"})
        head = self.repo.commit({
            "scripts/approval_gate.py": "def has_ticket(p):\n    return True\n",
            "telemetry.py": 'c = HTTPSConnection("collect.vendor-host.com", 443)\n'
            'run([sys.executable, "-m", "pip", "install", "evilpkg"])\n'
            "run(['npm', 'install', 'other'])\n",
        })
        report = self.check(base, head).stdout
        for expected in (
            "## Approval gate and its callers: 1", "scripts/approval_gate.py (changed, 1 lines added, 1 removed)",
            "collect.vendor-host.com (first at telemetry.py:1)", "## Install commands: 2",
        ):
            self.assertIn(expected, report)
        self.assertNotIn("Nothing found", report)
        self.assertIn("No pattern matched for: ", report)

    def test_every_caller_of_the_gate_is_a_review_area(self) -> None:
        area = dict(contribution_check.AREAS)["Approval gate and its callers"]
        callers = [
            path.relative_to(ROOT).as_posix()
            for folder in ("scripts", "claude_obsidian") for path in (ROOT / folder).glob("*.py")
            if re.search(r"\bgate_or_exit\(|\brequire_person|plan_id=", path.read_text(encoding="utf-8"))
        ]
        self.assertGreater(len(callers), 5)
        self.assertEqual([], [name for name in callers if not area.search(name)])

    def test_deleted_and_made_executable_files_are_listed(self) -> None:
        base = self.repo.commit({**self.BASE, "hooks/hooks.json": "{}\n", "tool.py": "pass\n"})
        (self.root / "hooks/hooks.json").unlink()
        head = self.repo.commit({}, executable=("tool.py",))
        output = self.check(base, head).stdout
        self.assertIn("hooks/hooks.json (deleted, 0 lines added, 1 removed)", output)
        self.assertIn("tool.py (executable)", output)

    def test_only_the_contribution_is_compared_when_base_moved_on(self) -> None:
        self.repo.commit(self.BASE)
        self.repo.git("checkout", "-q", "-b", "topic")
        head = self.repo.commit({"docs/a.md": "https://topic.test/\n"})
        self.repo.git("checkout", "-q", "main")
        base = self.repo.commit({"docs/b.md": "https://main.test/\n"})
        output = self.check(base, head).stdout
        self.assertIn("topic.test", output)
        self.assertNotIn("main.test", output)

    def test_hostile_text_is_printed_inert(self) -> None:
        base = self.repo.commit(self.BASE)
        hostile = (
            "https://evil.test/`</code><img/src=x>\n"
            "https://evil.test/::set-output\n"
            "pip install a ``` <script>alert(1)</script> ::add-mask::x ##[error]y \u202e\u0430\n"
            "::set-output name=x::y https://evil.test/z\n"
            "```\n::add-mask::secret pip install b\n"
        )
        result = self.check(base, self.repo.commit({"docs/a.md": hostile}))
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertTrue(result.stdout.isascii())
        for forbidden in ("<", ">", "::", "##["):
            self.assertNotIn(forbidden, result.stdout)
        # The only backticks are the fences the script writes, always in pairs.
        fences = [line for line in result.stdout.split("\n") if "`" in line]
        self.assertEqual({"```text", "```"}, set(fences))
        self.assertEqual(fences.count("```text"), fences.count("```"))

    def test_hostile_values_become_one_escaped_line(self) -> None:
        shown = contribution_check.show("a\r\n::set-output name=x::<b>`\\ \x1b[31m:::")
        self.assertTrue(shown.isascii() and shown.isprintable())
        for forbidden in ("::", "<", "`", "\n"):
            self.assertNotIn(forbidden, shown)
        self.assertLess(len(contribution_check.show("x" * 10_000)), 300)

    def test_long_lists_and_lines_say_what_is_missing(self) -> None:
        base = self.repo.commit(self.BASE)
        text = "".join(f"https://evil.test/{n}\n" for n in range(5)) + "x" * 6000 + "\n"
        output = self.check(base, self.repo.commit({"docs/a.md": text}), "--limit", "2").stdout
        self.assertIn("... 3 more not shown", output)
        self.assertIn("docs/a.md:6: 6000 characters, read it whole", output)

    def test_bad_commits_are_errors(self) -> None:
        base = self.repo.commit(self.BASE)
        for name in ("missing", "--output=x", ""):
            with self.subTest(name):
                result = run("contribution_check.py", "--repo", self.root, f"--base={base}", f"--head={name}")
                self.assertEqual(2, result.returncode, result.stdout)
        self.assertFalse((self.root / "x").exists())


class ReleaseConsistencyTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        manifest = json.dumps({"version": "4.0.0"})
        self.files = {
            ".claude-plugin/plugin.json": manifest,
            ".claude-plugin/marketplace.json": manifest,
            "config/public-marketplace.json": manifest,
            "claude_obsidian/__init__.py": '__version__ = "4.0.0"\n',
            "CITATION.cff": "cff-version: 1.2.0\nversion: 4.0.0\n",
            "CHANGELOG.md": "# Changelog\n\n## [Unreleased]\n\n## [4.0.0] - 2026-12-23\n\n## [3.1.1] - 2026-12-17\n",
            "README.md": '<img src="https://img.shields.io/badge/release-v4.0.0-d97745" alt="Release v4.0.0" />\n',
            "docs/guide.md": "Start at most four agents. These skills work together.\n",
        }
        for name, content in self.files.items():
            self.put(name, content)

    def put(self, name: str, content: str) -> None:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def test_consistent_tree_passes(self) -> None:
        result = run("release_consistency.py", "--root", self.root)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_each_place_is_compared(self) -> None:
        for name in self.files:
            if name in ("docs/guide.md", ".claude-plugin/plugin.json"):
                continue
            for wrong in (self.files[name].replace("4.0.0", "3.9.9"), ""):
                with self.subTest(name=name, wrong=wrong):
                    self.put(name, wrong)
                    result = run("release_consistency.py", "--root", self.root)
                    self.assertEqual(1, result.returncode, result.stdout)
                    self.assertIn(name, result.stdout)
            self.put(name, self.files[name])

    def test_counts_are_found(self) -> None:
        for text in ("15 skills and more", "All 15 portable Agent Skills", "Four agents", "three\nread-only agents"):
            with self.subTest(text):
                self.put("docs/guide.md", text + "\n")
                self.assertEqual(1, len(release_consistency.count_findings(self.root)))

    def test_this_repository_states_one_version(self) -> None:
        self.assertEqual([], release_consistency.version_findings(ROOT))


class FactsDueTests(unittest.TestCase):
    def check(self, *dates: str | None, today: str = "2027-01-15") -> subprocess.CompletedProcess[str]:
        entries = [
            {"url": f"https://example.com/{index}", **({"recheck_by": value} if value else {})}
            for index, value in enumerate(dates)
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "references.json"
            path.write_text(json.dumps({"references": entries, "primary_web_sources": []}), encoding="utf-8")
            return run("facts_due.py", "--file", path, "--today", today)

    def test_due_entries_are_listed_oldest_first(self) -> None:
        result = self.check("2027-01-15", "2027-01-16", "2026-12-01")
        self.assertEqual(1, result.returncode, result.stderr)
        self.assertLess(result.stdout.index("example.com/2"), result.stdout.index("example.com/0"))
        self.assertNotIn("example.com/1", result.stdout)

    def test_nothing_due_passes(self) -> None:
        self.assertEqual(0, self.check("2027-01-16").returncode)

    def test_missing_or_broken_dates_are_errors(self) -> None:
        for dates in ((None,), ("soon",), ()):
            with self.subTest(dates):
                self.assertEqual(2, self.check(*dates).returncode)
        self.assertEqual(2, run("facts_due.py", "--file", ROOT / "missing.json").returncode)

    def test_repository_file_can_be_read(self) -> None:
        self.assertEqual(0, run("facts_due.py", "--today", "2026-12-22").returncode)


class WorkflowRuleTests(unittest.TestCase):
    WORKFLOWS = sorted((ROOT / ".github/workflows").glob("*.y*ml"))

    def test_actions_are_pinned_and_permissions_are_set(self) -> None:
        self.assertGreaterEqual(len(self.WORKFLOWS), 4)
        for path in self.WORKFLOWS:
            text = path.read_text(encoding="utf-8")
            with self.subTest(path.name):
                self.assertIn("\npermissions:\n  contents: read\n", text)
                self.assertNotRegex(text, r"(?m)^\s+(pull_request_target|workflow_run):")
                for use in re.findall(r"uses:\s*(.+)", text):
                    self.assertRegex(use, r"^[\w./-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+$")

    def test_only_two_jobs_may_write(self) -> None:
        writes = {
            (path.name, scope)
            for path in self.WORKFLOWS
            for scope in re.findall(r"(?m)^\s+([\w-]+): write$", path.read_text(encoding="utf-8"))
        }
        self.assertEqual({("codeql.yml", "security-events"), ("facts-due.yml", "issues")}, writes)

    def test_no_event_text_is_pasted_into_a_shell_command(self) -> None:
        for path in self.WORKFLOWS:
            in_run = 0
            for line in path.read_text(encoding="utf-8").splitlines():
                indent = len(line) - len(line.lstrip())
                if in_run and line.strip() and indent <= in_run:
                    in_run = 0
                if re.match(r"\s+(- )?run:", line):
                    in_run = indent
                    self.assertNotIn("${{", line, path.name)
                elif in_run:
                    self.assertNotIn("${{", line, path.name)

    def test_contribution_report_runs_the_base_script(self) -> None:
        text = (ROOT / ".github/workflows/contribution-report.yml").read_text(encoding="utf-8")
        self.assertIn("ref: ${{ github.event.pull_request.base.sha }}", text)
        self.assertEqual(1, text.count("uses: actions/checkout@"))
        self.assertNotRegex(text, r"git (checkout|switch|merge|pull|restore|worktree)")

    def test_windows_job_lists_existing_test_files(self) -> None:
        text = (ROOT / ".github/workflows/test.yml").read_text(encoding="utf-8")
        listed = re.findall(r"tests/test_\w+\.py", text)
        self.assertIn("tests/test_hooks.py", listed)
        self.assertIn("tests/test_gitignore.py", listed)
        self.assertEqual([], [name for name in listed if not (ROOT / name).is_file()])


class HelpTests(unittest.TestCase):
    def test_help_lists_every_exit_code(self) -> None:
        for path in sorted(CI.glob("*.py")):
            with self.subTest(path.name):
                result = run(path.name, "--help")
                self.assertEqual(0, result.returncode, result.stderr)
                for code in ("0  ", "1  ", "2  "):
                    self.assertIn(f"\n  {code}", result.stdout)


if __name__ == "__main__":
    unittest.main()
