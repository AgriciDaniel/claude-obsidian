"""Pure-Python ``.gitignore`` evaluation for the deterministic lint engine.

This module reads ``.gitignore`` files found inside a scan root and answers
whether a relative path is ignored, following the documented gitignore
semantics that matter for link resolution:

- later patterns override earlier ones; deeper ``.gitignore`` files override
  shallower ones;
- ``!`` negation re-includes a previously excluded path;
- a pattern containing a non-trailing ``/`` is anchored to its
  ``.gitignore`` directory, otherwise it matches at any depth;
- a trailing ``/`` restricts a pattern to directories;
- ``*``, ``?``, and ``[...]`` character classes never cross ``/``; ``**`` does;
- everything inside an excluded directory stays excluded (``.gitignore``
  files inside excluded directories are not read).

Scope is deliberately narrow and deterministic: only ``.gitignore`` files
within the scan root are consulted, never ``.git/info/exclude``, the global
``core.excludesFile``, or a ``git`` subprocess. Matching is always
case-sensitive (git's default), even on case-insensitive filesystems where
git with ``core.ignorecase=true`` would fold case; reading git config would
break the process-free contract. Symlinked ``.gitignore`` files are skipped,
matching the engine's symlink hygiene.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

_MAX_GITIGNORE_BYTES = 1024 * 1024


@dataclass(frozen=True)
class _Rule:
    regex: re.Pattern[str]
    negate: bool
    dir_only: bool


def _trailing_backslashes(value: str, end: int | None = None) -> int:
    cursor = (len(value) if end is None else end) - 1
    count = 0
    while cursor >= 0 and value[cursor] == "\\":
        count += 1
        cursor -= 1
    return count


def _escape_class_char(char: str) -> str:
    return "\\" + char if char in "\\]-^[&~|" else char


def _translate_bracket(pattern: str, start: int) -> tuple[str, int] | None:
    cursor = start + 1
    negate = cursor < len(pattern) and pattern[cursor] in {"!", "^"}
    if negate:
        cursor += 1
    first = cursor
    items: list[tuple[str, bool]] = []
    closed = False
    while cursor < len(pattern):
        char = pattern[cursor]
        if char == "]" and cursor > first:
            closed = True
            cursor += 1
            break
        if char == "\\":
            if cursor + 1 >= len(pattern):
                return None
            items.append((pattern[cursor + 1], False))
            cursor += 2
            continue
        items.append((char, char == "-"))
        cursor += 1
    if not closed or not items:
        return None
    body: list[str] = []
    pos = 0
    while pos < len(items):
        char, _ = items[pos]
        if pos + 2 < len(items) and items[pos + 1][1]:
            end_char = items[pos + 2][0]
            if ord(char) <= ord(end_char):
                body.append(
                    f"{_escape_class_char(char)}-{_escape_class_char(end_char)}"
                )
            else:
                body.append(_escape_class_char(char))
            pos += 3
            continue
        body.append(_escape_class_char(char))
        pos += 1
    prefix = "^" if negate else ""
    return f"(?!/)[{prefix}{''.join(body)}]", cursor


def _translate(pattern: str) -> str | None:
    parts: list[str] = []
    index = 0
    at_segment_start = True
    while index < len(pattern):
        if at_segment_start:
            if pattern.startswith("**/", index):
                while pattern.startswith("**/", index):
                    index += 3
                if pattern[index:] == "**":
                    parts.append(".*")
                    break
                parts.append("(?:[^/]+/)*")
                continue
            if pattern[index:] == "**":
                parts.append(".*")
                break
        char = pattern[index]
        if char == "\\":
            if index + 1 >= len(pattern):
                return None
            escaped = pattern[index + 1]
            parts.append("/" if escaped == "/" else re.escape(escaped))
            index += 2
            at_segment_start = escaped == "/"
            continue
        if char == "/":
            parts.append("/")
            index += 1
            at_segment_start = True
            continue
        at_segment_start = False
        if char == "*":
            while index < len(pattern) and pattern[index] == "*":
                index += 1
            parts.append("[^/]*")
            continue
        if char == "?":
            parts.append("[^/]")
        elif char == "[":
            translated = _translate_bracket(pattern, index)
            if translated is None:
                return None
            expr, index = translated
            parts.append(expr)
            continue
        else:
            parts.append(re.escape(char))
        index += 1
    return "".join(parts)


def _parse_line(line: str) -> _Rule | None:
    line = line.rstrip("\r\n")
    if not line or line.startswith("#"):
        return None
    while line.endswith(" ") and _trailing_backslashes(line, len(line) - 1) % 2 == 0:
        line = line[:-1]
    if not line or _trailing_backslashes(line) % 2 == 1:
        return None
    negate = line.startswith("!")
    if negate:
        line = line[1:]
    elif line.startswith("\\!") or line.startswith("\\#"):
        line = line[1:]
    dir_only = line.endswith("/")
    if dir_only:
        line = line.rstrip("/")
    if not line:
        return None
    anchored = line.startswith("/") or "/" in line
    line = line.lstrip("/")
    if not line:
        return None
    translated = _translate(line)
    if translated is None:
        return None
    prefix = "" if anchored else "(?:.*/)?"
    try:
        regex = re.compile(prefix + translated)
    except re.error:
        return None
    return _Rule(regex=regex, negate=negate, dir_only=dir_only)


def _parse_gitignore(path: Path) -> tuple[_Rule, ...]:
    try:
        if path.is_symlink() or not path.is_file():
            return ()
        if path.stat().st_size > _MAX_GITIGNORE_BYTES:
            return ()
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ()
    rules = []
    for line in text.splitlines():
        rule = _parse_line(line)
        if rule is not None:
            rules.append(rule)
    return tuple(rules)


class GitignoreMatcher:
    """Lazily evaluate gitignore status for paths relative to ``root``.

    Paths use POSIX separators and are relative to the scan root. Results are
    cached; the matcher performs only file reads and never writes.
    """

    def __init__(self, root: Path) -> None:
        self._root = root
        self._rules: dict[str, tuple[_Rule, ...]] = {}
        self._dir_ignored: dict[str, bool] = {"": False}

    def _rules_for(self, rel_dir: str) -> tuple[_Rule, ...]:
        cached = self._rules.get(rel_dir)
        if cached is None:
            absolute = self._root if rel_dir == "" else self._root / rel_dir
            cached = _parse_gitignore(absolute / ".gitignore")
            self._rules[rel_dir] = cached
        return cached

    def _match(self, rel_path: str, is_dir: bool) -> bool | None:
        """Return the last matching rule's verdict across scopes, or None."""
        parent = str(PurePosixPath(rel_path).parent)
        if parent == ".":
            parent = ""
        scopes = [""]
        if parent:
            pieces = parent.split("/")
            for index in range(len(pieces)):
                scopes.append("/".join(pieces[: index + 1]))
        verdict: bool | None = None
        for scope in scopes:
            if scope == "":
                candidate = rel_path
            else:
                candidate = rel_path[len(scope) + 1 :]
            for rule in self._rules_for(scope):
                if rule.dir_only and not is_dir:
                    continue
                if rule.regex.fullmatch(candidate):
                    verdict = not rule.negate
        return verdict

    def _is_dir_ignored(self, rel_dir: str) -> bool:
        cached = self._dir_ignored.get(rel_dir)
        if cached is not None:
            return cached
        parent = str(PurePosixPath(rel_dir).parent)
        if parent == ".":
            parent = ""
        if self._is_dir_ignored(parent):
            result = True
        else:
            result = self._match(rel_dir, is_dir=True) is True
        self._dir_ignored[rel_dir] = result
        return result

    def is_ignored(self, rel_path: str) -> bool:
        """Return True when the file at ``rel_path`` is gitignored."""
        normalized = rel_path.strip("/")
        if not normalized:
            return False
        parent = str(PurePosixPath(normalized).parent)
        if parent == ".":
            parent = ""
        if parent and self._is_dir_ignored(parent):
            return True
        return self._match(normalized, is_dir=False) is True
