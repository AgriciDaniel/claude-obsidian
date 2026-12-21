#!/usr/bin/env python3
"""Hermetic tests for pure-Python ``.gitignore`` evaluation."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from claude_obsidian import lint_engine
from claude_obsidian.gitignore import GitignoreMatcher


class GitignoreMatcherTests(unittest.TestCase):
    def _matcher(self, files: dict[str, str]) -> GitignoreMatcher:
        self._directory = tempfile.TemporaryDirectory()
        self.addCleanup(self._directory.cleanup)
        root = Path(self._directory.name)
        for relative, content in files.items():
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        return GitignoreMatcher(root)

    def test_no_gitignore_means_nothing_is_ignored(self) -> None:
        matcher = self._matcher({"wiki/page.md": "x"})
        self.assertFalse(matcher.is_ignored("wiki/page.md"))

    def test_unanchored_pattern_matches_any_depth(self) -> None:
        matcher = self._matcher({".gitignore": "build\n"})
        self.assertTrue(matcher.is_ignored("build"))
        self.assertTrue(matcher.is_ignored("deep/nested/build"))
        self.assertFalse(matcher.is_ignored("buildinfo"))

    def test_anchored_pattern_matches_only_at_scope_root(self) -> None:
        matcher = self._matcher({".gitignore": "/build\n"})
        self.assertTrue(matcher.is_ignored("build"))
        self.assertFalse(matcher.is_ignored("deep/build"))

    def test_dir_only_pattern_excludes_contents_but_not_same_named_file(self) -> None:
        matcher = self._matcher({".gitignore": "bin/\n", "bin/tool": "x"})
        self.assertTrue(matcher.is_ignored("bin/tool"))
        self.assertTrue(matcher.is_ignored("sub/bin/tool"))
        self.assertFalse(matcher.is_ignored("docs/bin"))

    def test_negation_reincludes_a_file(self) -> None:
        matcher = self._matcher({".gitignore": "*.log\n!keep.log\n"})
        self.assertTrue(matcher.is_ignored("debug.log"))
        self.assertFalse(matcher.is_ignored("keep.log"))

    def test_contents_of_excluded_directory_stay_excluded(self) -> None:
        matcher = self._matcher(
            {".gitignore": "out/\n", "out/.gitignore": "!wanted.txt\n"}
        )
        self.assertTrue(matcher.is_ignored("out/wanted.txt"))

    def test_nested_gitignore_is_scoped_to_its_directory(self) -> None:
        matcher = self._matcher({"sub/.gitignore": "local.txt\n"})
        self.assertTrue(matcher.is_ignored("sub/local.txt"))
        self.assertFalse(matcher.is_ignored("local.txt"))

    def test_deeper_gitignore_overrides_shallower(self) -> None:
        matcher = self._matcher(
            {".gitignore": "*.tmp\n", "sub/.gitignore": "!special.tmp\n"}
        )
        self.assertTrue(matcher.is_ignored("sub/other.tmp"))
        self.assertFalse(matcher.is_ignored("sub/special.tmp"))

    def test_double_star_patterns(self) -> None:
        matcher = self._matcher({".gitignore": "docs/**\n**/node.bin\na/**/b\n"})
        self.assertTrue(matcher.is_ignored("docs/x/y.md"))
        self.assertFalse(matcher.is_ignored("docs"))
        self.assertTrue(matcher.is_ignored("deep/tree/node.bin"))
        self.assertTrue(matcher.is_ignored("a/b"))
        self.assertTrue(matcher.is_ignored("a/x/y/b"))
        self.assertFalse(matcher.is_ignored("a/x/c"))

    def test_character_classes_and_question_mark(self) -> None:
        matcher = self._matcher({".gitignore": "*.py[cod]\nfile?.txt\n"})
        self.assertTrue(matcher.is_ignored("mod.pyc"))
        self.assertFalse(matcher.is_ignored("mod.py"))
        self.assertTrue(matcher.is_ignored("file1.txt"))
        self.assertFalse(matcher.is_ignored("file10.txt"))

    def test_comments_blanks_and_escapes(self) -> None:
        matcher = self._matcher({".gitignore": "# note\n\n\\#literal\n"})
        self.assertTrue(matcher.is_ignored("#literal"))
        self.assertFalse(matcher.is_ignored("# note"))

    def test_symlinked_gitignore_is_not_read(self) -> None:
        matcher = self._matcher({"real-ignore.txt": "secret\n"})
        root = Path(self._directory.name)
        try:
            os.symlink(root / "real-ignore.txt", root / ".gitignore")
        except (OSError, NotImplementedError):
            self.skipTest("platform does not support symlinks")
        self.assertFalse(matcher.is_ignored("secret"))

    def test_bracket_expressions_never_cross_path_separators(self) -> None:
        negated = self._matcher({".gitignore": "*[!a-z0-9._-]*\n"})
        self.assertFalse(negated.is_ignored("wiki/clean-note.md"))
        self.assertTrue(negated.is_ignored("wiki/bad note.md"))

        single = self._matcher({".gitignore": "note-[!0]b.md\n"})
        self.assertFalse(single.is_ignored("note-/b.md"))
        self.assertTrue(single.is_ignored("note-1b.md"))

        slash_spanning_range = self._matcher({".gitignore": "*[--0]*\n"})
        self.assertFalse(slash_spanning_range.is_ignored("wiki/README"))
        self.assertTrue(slash_spanning_range.is_ignored("wiki/a-b"))
        self.assertTrue(slash_spanning_range.is_ignored("wiki/a.b"))
        self.assertTrue(slash_spanning_range.is_ignored("wiki/a0b"))

        slash_in_pos = self._matcher({".gitignore": "foo[a/b]bar\n"})
        self.assertTrue(slash_in_pos.is_ignored("fooabar"))
        self.assertTrue(slash_in_pos.is_ignored("foobbar"))
        self.assertFalse(slash_in_pos.is_ignored("foo/bar"))
        self.assertFalse(slash_in_pos.is_ignored("sub/fooabar"))

        slash_in_neg = self._matcher({".gitignore": "foo[!a/b]bar\n"})
        self.assertTrue(slash_in_neg.is_ignored("foocbar"))
        self.assertFalse(slash_in_neg.is_ignored("fooabar"))
        self.assertFalse(slash_in_neg.is_ignored("foo/bar"))

    def test_bracket_leading_close_escapes_and_malformed_classes(self) -> None:
        matcher = self._matcher(
            {
                ".gitignore": (
                    "[!]]foo.md\n"
                    "[^]]bar.md\n"
                    "[]a]baz.md\n"
                    "tag[a\\]b]end.md\n"
                    "lit[\\d]num.md\n"
                    "dash[a\\-z]end.md\n"
                    "unclosed[abc\n"
                    "empty[]class\n"
                    "empty[!]neg\n"
                )
            }
        )
        self.assertTrue(matcher.is_ignored("afoo.md"))
        self.assertFalse(matcher.is_ignored("]foo.md"))
        self.assertTrue(matcher.is_ignored("abar.md"))
        self.assertFalse(matcher.is_ignored("]bar.md"))
        self.assertTrue(matcher.is_ignored("]baz.md"))
        self.assertTrue(matcher.is_ignored("abaz.md"))
        self.assertFalse(matcher.is_ignored("bbaz.md"))
        self.assertTrue(matcher.is_ignored("tagaend.md"))
        self.assertTrue(matcher.is_ignored("tag]end.md"))
        self.assertTrue(matcher.is_ignored("tagbend.md"))
        self.assertTrue(matcher.is_ignored("litdnum.md"))
        self.assertFalse(matcher.is_ignored("lit5num.md"))
        self.assertTrue(matcher.is_ignored("dashaend.md"))
        self.assertTrue(matcher.is_ignored("dash-end.md"))
        self.assertTrue(matcher.is_ignored("dashzend.md"))
        self.assertFalse(matcher.is_ignored("dashmend.md"))
        self.assertFalse(matcher.is_ignored("unclosed[abc"))
        self.assertFalse(matcher.is_ignored("uncloseda"))
        self.assertFalse(matcher.is_ignored("empty[]class"))
        self.assertFalse(matcher.is_ignored("empty[!]neg"))

    def test_trailing_space_and_backslash_escapes(self) -> None:
        matcher = self._matcher(
            {
                ".gitignore": (
                    "plain   \n"
                    "escaped\\ \n"
                    "escaped_then_pad\\  \n"
                    "even_slashes\\\\ \n"
                    "odd_slashes\\\\\\ \n"
                    "dangling\\\n"
                    "slash\\/mid\n"
                )
            }
        )
        self.assertTrue(matcher.is_ignored("plain"))
        self.assertFalse(matcher.is_ignored("plain   "))
        self.assertTrue(matcher.is_ignored("escaped "))
        self.assertFalse(matcher.is_ignored("escaped"))
        self.assertTrue(matcher.is_ignored("escaped_then_pad "))
        self.assertFalse(matcher.is_ignored("escaped_then_pad  "))
        self.assertTrue(matcher.is_ignored("even_slashes\\"))
        self.assertFalse(matcher.is_ignored("even_slashes\\ "))
        self.assertTrue(matcher.is_ignored("odd_slashes\\ "))
        self.assertFalse(matcher.is_ignored("odd_slashes\\"))
        self.assertFalse(matcher.is_ignored("dangling\\"))
        self.assertFalse(matcher.is_ignored("dangling"))
        self.assertTrue(matcher.is_ignored("slash/mid"))
        self.assertFalse(matcher.is_ignored("sub/slash/mid"))

    def test_lint_resolution_preserves_subdirectory_notes_under_negated_class(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "vault"
            files = {
                ".gitignore": "wiki/*[!a-zA-Z0-9._-]*\nbuild[!]]/\n",
                "bin/Topic": "unignored artifact\n",
                "build0/Shadow": "ignored build artifact\n",
                "wiki/concepts/Topic.md": "# Canonical topic\n",
                "wiki/concepts/Shadow.md": "# Canonical shadow\n",
                "wiki/Note.md": "[[Topic]] and [[Shadow]]\n",
            }
            for relative, content in files.items():
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
            report = lint_engine.lint_vault(root)
        # Neither bin/Topic nor wiki/concepts/Topic.md is gitignored, so [[Topic]]
        # stays genuinely ambiguous; meanwhile build0/ is ignored by build[!]]/,
        # so [[Shadow]] resolves unambiguously to wiki/concepts/Shadow.md.
        self.assertEqual(1, len(report["ambiguous_targets"]))
        self.assertEqual("Topic", report["ambiguous_targets"][0]["target"])
        self.assertEqual(
            ["bin/Topic", "wiki/concepts/Topic.md"],
            report["ambiguous_targets"][0]["candidates"],
        )
        self.assertEqual([], report["dead_links"])


if __name__ == "__main__":
    unittest.main()
