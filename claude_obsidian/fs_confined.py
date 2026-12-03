"""Layer-1 confined filesystem read and directory-fsync helpers."""

from __future__ import annotations

import errno
import os
import stat
from pathlib import Path

from .paths import (
    VaultSelectionError,
    assert_within,
    canonical,
    is_name_surrogate,
)

_IGNORED_DIR_FSYNC_ERRNOS = frozenset(
    code
    for name in ("EINVAL", "ENOTSUP", "EOPNOTSUPP", "EROFS")
    if (code := getattr(errno, name, None)) is not None
)


def fsync_directory_fd(fd: int) -> None:
    """Fsync a directory descriptor, ignoring only unsupported-FS errnos.

    Never swallows genuine I/O or out-of-space errors (EIO, ENOSPC).
    """

    try:
        os.fsync(fd)
    except OSError as exc:
        if exc.errno in _IGNORED_DIR_FSYNC_ERRNOS:
            return
        raise


def read_confined_regular_bytes(
    root: Path,
    relative: str | Path,
    *,
    limit: int,
) -> bytes | None:
    """Read one regular file strictly inside ``root`` without following symlinks or blocking on FIFOs.

    Returns ``None`` if the file does not exist or fails confinement. Raises
    ``ValueError`` if the file exceeds ``limit`` bytes.
    """

    raw_root = Path(root)
    base = canonical(raw_root)
    rel = Path(relative)
    if rel.is_absolute():
        matched: Path | None = None
        for candidate_root in (raw_root, raw_root.expanduser(), base):
            try:
                matched = rel.relative_to(candidate_root)
                break
            except ValueError:
                continue
        if matched is None:
            return None
        rel = matched
    if not rel.parts or any(part in {"", ".", ".."} for part in rel.parts):
        return None

    dir_flags = (
        os.O_RDONLY
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    file_flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )

    if os.name != "nt" and os.open in os.supports_dir_fd and hasattr(os, "O_DIRECTORY"):
        try:
            parent_fd = os.open(base, dir_flags)
        except OSError:
            return None
        try:
            for part in rel.parts[:-1]:
                child = os.open(part, dir_flags, dir_fd=parent_fd)
                os.close(parent_fd)
                parent_fd = child
            descriptor = os.open(rel.parts[-1], file_flags, dir_fd=parent_fd)
        except OSError:
            os.close(parent_fd)
            return None
        os.close(parent_fd)
    else:
        target = base / rel
        try:
            resolved = assert_within(base, target)
        except VaultSelectionError:
            return None
        if target.is_symlink() or resolved != target.resolve(strict=False):
            return None
        cursor = base
        for part in rel.parts:
            cursor = cursor / part
            try:
                meta = cursor.lstat()
            except OSError:
                return None
            if is_name_surrogate(meta):
                return None
        try:
            descriptor = os.open(target, file_flags)
        except OSError:
            return None

    try:
        with os.fdopen(descriptor, "rb") as handle:
            meta = os.fstat(handle.fileno())
            if not stat.S_ISREG(meta.st_mode):
                return None
            data = handle.read(limit + 1)
    except OSError:
        return None
    if len(data) > limit:
        raise ValueError(f"{rel.as_posix()} exceeds the {limit}-byte read limit")
    return data


__all__ = [
    "fsync_directory_fd",
    "read_confined_regular_bytes",
]
