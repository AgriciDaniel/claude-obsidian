#!/usr/bin/env python3
"""Hermetic tests for pure-Python ``.gitignore`` evaluation."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from claude_obsidian.gitignore import GitignoreMatcher


# (.gitignore line, paths git ignores, paths git does not ignore). Every value
# was read from ``git check-ignore --no-index`` in a temporary repository with
# git 2.56.1 on 2026-12-22, so the test itself needs no git.
GIT_VERIFIED = (
    ('*[!a-z0-9._-]*', ('wiki/Bad Note.md',), ('wiki/clean-note.md',)),
    ('a[!s]b', ('axb',), ('a/b', 'asb')),
    ('a[^s]b', ('axb',), ('a/b', 'asb')),
    ('a[/]b', (), ('a/b',)),
    ('a[+-9]b/c', ('a5b/c',), ('a/b/c',)),
    ('[!]]foo.md', ('afoo.md',), (']foo.md',)),
    ('[]a]x', (']x', 'ax'), ('bx',)),
    ('[^]a]x', ('bx',), (']x',)),
    ('tag[a\\]b]end.md', ('tag]end.md', 'tagaend.md'), ('tag\\end.md',)),
    ('[\\a-c]x', ('bx',), ('\\x',)),
    ('[a-\\c]x', ('bx',), ('dx',)),
    ('[a-]x', ('-x', 'ax'), ('bx',)),
    ('[c-a]x', ('cx',), ('bx',)),
    ('[!!]x', ('ax',), ('!x',)),
    ('[a^]x', ('^x',), ('bx',)),
    ('[&&a]x', ('&x', 'ax'), ()),
    ('unclosed[abc', (), ('unclosed[abc', 'unclosedaabc', 'unclosed')),
    ('x[]', (), ('x[]', 'x]')),
    ('x[a\\]', (), ('xa', 'x[a]')),
    ('esc\\*.md', ('esc*.md',), ('escx.md',)),
    ('a\\bc', ('abc',), ('a\\bc',)),
    ('tail\\', (), ('tail', 'tail\\')),
    ('trail  ', ('trail',), ('trail  ',)),
    ('kept\\ ', ('kept ',), ('kept',)),
    ('two\\  ', ('two ',), ('two  ', 'two')),
    ('even\\\\ ', ('even\\',), ('even\\ ',)),
    ('tab\t', ('tab\t',), ('tab',)),
    ('*[[:space:]]*', ('a b.md', 'a\tb'), ('a\x0bb', 'dir/ab.md')),
    ('x[[:digit:]].md', ('x7.md',), ('xa.md', 'x:.md')),
    ('[[:alpha:]_]x', ('ax', '_x'), ('1x',)),
    ('[![:alpha:]]x', ('1x',), ('ax', 'a/x')),
    ('[[:upper:][:digit:]]x', ('Ax', '5x'), ('ax',)),
    ('[[:nope:]]x', (), ('nx', ':x')),
    ('[:alpha:]x', ('ax', ':x'), ('zx',)),
    ('[[:a]x', ('[x', ':x'), ('bx',)),
    ('?.md', ('a.md',), ('\xe9.md',)),
    ('\xe9*.md', ('\xe9t\xe9.md',), ('e.md',)),
    ('a**b', ('axxb',), ('a/x/b',)),
    ('d/a**b', ('d/axxb',), ('d/a/x/b',)),
    ('d/a**/b', ('d/ax/b',), ('d/a/x/b', 'd/ab')),
    ('d/**/b', ('d/b', 'd/x/y/b'), ('db',)),
    ('***/n', ('n', 'x/y/n'), ()),
    ('**/**/n', ('n', 'x/y/n'), ()),
    ('d/*/b', ('d/x/b',), ('d/x/y/b',)),
    ('d/***', ('d/x/y',), ()),
    ('dbl//', (), ('dbl/f', 'dbl')),
    ('//lead', (), ('lead', 'x/lead')),
    ('\\!bang', ('!bang',), ('bang',)),
    ('\\#hash', ('#hash',), ()),
    ('crlf\r', ('crlf',), ()),
    ('\ufeffbom', ('bom',), ()),
    ('a\u2028b', ('a\u2028b',), ('b',)),
    ('*\n!k[!x]p', ('kxp', 'd/kep'), ('kep',)),
)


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

    def test_patterns_agree_with_git(self) -> None:
        for pattern, ignored, kept in GIT_VERIFIED:
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root / ".gitignore").write_bytes((pattern + "\n").encode("utf-8"))
                matcher = GitignoreMatcher(root)
                for path in ignored:
                    with self.subTest(pattern=pattern, path=path):
                        self.assertTrue(matcher.is_ignored(path))
                for path in kept:
                    with self.subTest(pattern=pattern, path=path):
                        self.assertFalse(matcher.is_ignored(path))

    def test_hostile_patterns_finish_quickly(self) -> None:
        hostile = {
            "stars": "*a" * 5000,
            "stars then mismatch": "*a" * 1000 + "b" + "*" * 7999,
            "double stars": "**/a*" * 2000,
            "open brackets": "[" * 10000,
            "negated classes": "[!b]" * 2500,
            "posix openers": "[" + "[:" * 4999 + "]",
            "ranges": "[" + "a-z" * 3332 + "]*c",
            "backslashes": "\\" * 10000,
            "long literal": "*" + "a" * 500000,
            "spaces": "a" + " " * 9998 + "b",
        }
        path = "a" * 3000 + "/" + "a" * 1000
        for name, pattern in hostile.items():
            with self.subTest(name):
                matcher = self._matcher({".gitignore": pattern + "\n"})
                started = time.perf_counter()
                matcher.is_ignored(path)
                self.assertLess(time.perf_counter() - started, 5.0)

    def test_symlinked_gitignore_is_not_read(self) -> None:
        matcher = self._matcher({"real-ignore.txt": "secret\n"})
        root = Path(self._directory.name)
        try:
            os.symlink(root / "real-ignore.txt", root / ".gitignore")
        except (OSError, NotImplementedError):
            self.skipTest("platform does not support symlinks")
        self.assertFalse(matcher.is_ignored("secret"))


if __name__ == "__main__":
    unittest.main()
