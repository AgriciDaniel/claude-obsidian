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
- ``*``, ``?`` and bracket classes never match ``/``; ``**`` does;
- bracket classes follow git: ``!`` or ``^`` negates, a leading ``]`` is a
  member, a backslash escapes, POSIX names such as ``[[:space:]]`` work, and a
  pattern with an unclosed class matches nothing;
- matching is by byte, as in git, so ``?`` is one byte of a UTF-8 name;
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

from collections.abc import Iterable
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path, PurePosixPath

_MAX_GITIGNORE_BYTES = 1024 * 1024
_SLASH = ord("/")
_GLOB_SPECIAL = b"*?[\\"

# A byte set is a 256 bit integer: bit N is set when byte N is a member.
_ANY = (1 << 256) - 1
_NOT_SLASH = _ANY & ~(1 << _SLASH)


def _byte_set(values: bytes) -> int:
    result = 0
    for value in values:
        result |= 1 << value
    return result


def _byte_range(first: int, last: int) -> int:
    return (1 << (last + 1)) - (1 << first) if first <= last else 0


_DIGIT = _byte_range(0x30, 0x39)
_UPPER = _byte_range(0x41, 0x5A)
_LOWER = _byte_range(0x61, 0x7A)
_GRAPH = _byte_range(0x21, 0x7E)
# git's own ASCII tables, not the C locale: [:space:] has no \v or \f.
_POSIX_CLASSES = {
    b"alnum": _DIGIT | _UPPER | _LOWER,
    b"alpha": _UPPER | _LOWER,
    b"blank": _byte_set(b" \t"),
    b"cntrl": _byte_range(0x00, 0x1F) | 1 << 0x7F,
    b"digit": _DIGIT,
    b"graph": _GRAPH,
    b"lower": _LOWER,
    b"print": _GRAPH | 1 << 0x20,
    b"punct": _GRAPH & ~(_DIGIT | _UPPER | _LOWER),
    b"space": _byte_set(b" \t\n\r"),
    b"upper": _UPPER,
    b"xdigit": _DIGIT | _byte_set(b"abcdefABCDEF"),
}


@dataclass(frozen=True)
class _Step:
    """One position of a compiled pattern.

    ``take`` holds the bytes that move to the next position, ``stay`` the bytes
    that keep this one, and ``skip`` how many following positions are reached
    without reading a byte.
    """

    take: int = 0
    stay: int = 0
    skip: int = 0


_STAR = _Step(stay=_NOT_SLASH, skip=1)
_GLOBSTAR = _Step(stay=_ANY, skip=1)
# ``**/`` is nothing at all, or any text that ends with a slash.
_GLOBSTAR_SLASH = (_Step(skip=2), _Step(take=1 << _SLASH, stay=_ANY))


@dataclass(frozen=True)
class _Glob:
    """A compiled pattern, matched in one pass over the path.

    All reachable positions are tracked together as bits of one integer, so
    there is no backtracking and a hostile pattern cannot blow up.
    """

    steps: tuple[_Step, ...]

    @cached_property
    def _min_length(self) -> int:
        # The second half of ``**/`` takes a byte too, but can be skipped.
        return sum(1 for step in self.steps if step.take and not step.stay)

    @cached_property
    def _skips(self) -> tuple[int, int]:
        return (
            self._positions(step.skip >= 1 for step in self.steps),
            self._positions(step.skip >= 2 for step in self.steps),
        )

    @cached_property
    def _moves(self) -> dict[int, tuple[int, int]]:
        return {}

    @staticmethod
    def _positions(flags: Iterable[object]) -> int:
        bits = "".join("1" if flag else "0" for flag in flags)
        return int(bits[::-1] or "0", 2)

    def _advance(self, state: int) -> int:
        one, two = self._skips
        while True:
            grown = state | (state & one) << 1 | (state & two) << 2
            if grown == state:
                return state
            state = grown

    def matches(self, text: bytes) -> bool:
        if len(text) < self._min_length:
            return False
        moves = self._moves
        state = self._advance(1)
        for byte in text:
            move = moves.get(byte)
            if move is None:
                move = moves[byte] = (
                    self._positions(step.take >> byte & 1 for step in self.steps),
                    self._positions(step.stay >> byte & 1 for step in self.steps),
                )
            state = self._advance((state & move[0]) << 1 | state & move[1])
            if not state:
                return False
        return bool(state >> len(self.steps) & 1)


@dataclass(frozen=True)
class _Rule:
    prefix: bytes
    glob: _Glob
    needle: bytes  # longest plain text inside the glob; a cheap first check
    negate: bool
    dir_only: bool
    basename_only: bool

    def matches(self, path: bytes, name: bytes) -> bool:
        text = name if self.basename_only else path
        if not text.startswith(self.prefix) or self.needle not in text:
            return False
        rest = text[len(self.prefix) :]
        return self.glob.matches(rest) if self.glob.steps else not rest


def _parse_class(pattern: bytes, index: int) -> tuple[int, int] | None:
    """Parse the bracket class whose ``[`` is at ``index``.

    Returns its byte set and the index after its ``]``, or ``None`` when the
    class is unclosed or names an unknown POSIX class. git matches nothing
    with such a pattern.
    """
    size = len(pattern)
    index += 1
    negated = pattern[index : index + 1] in (b"!", b"^")
    if negated:
        index += 1
    members = 0
    previous: int | None = None  # possible start of a range
    close = -1
    first = True
    while index < size:
        char = pattern[index]
        if char == ord("]") and not first:
            # A class never matches a slash, negated or not.
            members = (_ANY & ~members if negated else members) & _NOT_SLASH
            return members, index + 1
        first = False
        if char == ord("[") and pattern[index + 1 : index + 2] == b":":
            start = index + 2
            if close < start:
                close = pattern.find(b"]", start)
                if close < 0:
                    return None
            if close > start and pattern[close - 1] == ord(":"):
                named = _POSIX_CLASSES.get(pattern[start : close - 1])
                if named is None:
                    return None
                members |= named
                previous = None
                index = close + 1
                continue
        is_range = (
            char == ord("-")
            and previous is not None
            and index + 1 < size
            and pattern[index + 1] != ord("]")
        )
        if is_range:
            index += 1
            char = pattern[index]
        if char == ord("\\"):
            index += 1
            if index >= size:
                return None
            char = pattern[index]
        if is_range:
            assert previous is not None
            members |= _byte_range(previous, char)
            previous = None
        else:
            members |= 1 << char
            previous = char
        index += 1
    return None


def _compile_glob(pattern: bytes, index: int) -> _Glob | None:
    """Translate ``pattern`` from ``index``, left to right, in one pass.

    ``None`` means that no path can match.
    """
    steps: list[_Step] = []
    size = len(pattern)
    while index < size:
        char = pattern[index]
        if char == ord("*"):
            start = index
            while index < size and pattern[index] == ord("*"):
                index += 1
            # Two or more stars cross slashes only as a whole path segment.
            following = pattern[index : index + 2]
            if (
                index - start < 2
                or (start > 0 and pattern[start - 1] != _SLASH)
                or not (following[:1] in (b"", b"/") or following == b"\\/")
            ):
                steps.append(_STAR)
            elif following[:1] == b"/":
                index += 1
                # ``**/**/`` means the same as ``**/``.
                if tuple(steps[-2:]) != _GLOBSTAR_SLASH:
                    steps.extend(_GLOBSTAR_SLASH)
            else:
                steps.append(_GLOBSTAR)
            continue
        if char == ord("["):
            parsed = _parse_class(pattern, index)
            if parsed is None:
                return None
            members, index = parsed
            steps.append(_Step(take=members))
            continue
        if char == ord("?"):
            steps.append(_Step(take=_NOT_SLASH))
        else:
            if char == ord("\\"):
                index += 1
                if index >= size:
                    return None
                char = pattern[index]
            steps.append(_Step(take=1 << char))
        index += 1
    return _Glob(tuple(steps))


def _trim_trailing_spaces(line: bytes) -> bytes:
    """Drop unescaped trailing spaces; a backslash protects the next byte."""
    trimmed = line.rstrip(b" ")
    if trimmed == line:
        return line
    backslashes = len(trimmed) - len(trimmed.rstrip(b"\\"))
    return line[: len(trimmed) + backslashes % 2]


def _parse_line(line: bytes) -> _Rule | None:
    if line.startswith(b"#"):
        return None
    line = _trim_trailing_spaces(line.removesuffix(b"\r").split(b"\0", 1)[0])
    negate = line.startswith(b"!")
    if negate:
        line = line[1:]
    # Exactly one slash is dropped at each end: ``a//`` matches nothing in git.
    dir_only = line.endswith(b"/")
    if dir_only:
        line = line[:-1]
    if not line:
        return None
    basename_only = b"/" not in line
    line = line.removeprefix(b"/")
    # Most patterns start with plain text: compare it directly, glob the rest.
    literal = 0
    while literal < len(line) and line[literal] not in _GLOB_SPECIAL:
        literal += 1
    glob = _compile_glob(line, literal)
    if glob is None:
        return None
    needle = run = bytearray()
    for step in glob.steps:
        if step.stay or step.skip or step.take.bit_count() != 1:
            run = bytearray()
            continue
        run.append(step.take.bit_length() - 1)
        if len(run) > len(needle):
            needle = run
    return _Rule(
        prefix=line[:literal],
        glob=glob,
        needle=bytes(needle),
        negate=negate,
        dir_only=dir_only,
        basename_only=basename_only,
    )


def _parse_gitignore(path: Path) -> tuple[_Rule, ...]:
    try:
        if path.is_symlink() or not path.is_file():
            return ()
        if path.stat().st_size > _MAX_GITIGNORE_BYTES:
            return ()
        data = path.read_bytes()
    except OSError:
        return ()
    rules = []
    for line in data.removeprefix(b"\xef\xbb\xbf").split(b"\n"):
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
        name = rel_path.rpartition("/")[2].encode("utf-8", "surrogateescape")
        # The last matching rule of the deepest file wins, so look there first.
        for scope in reversed(scopes):
            rules = self._rules_for(scope)
            if not rules:
                continue
            candidate = rel_path[len(scope) + 1 :] if scope else rel_path
            path = candidate.encode("utf-8", "surrogateescape")
            for rule in reversed(rules):
                if rule.dir_only and not is_dir:
                    continue
                if rule.matches(path, name):
                    return not rule.negate
        return None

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
