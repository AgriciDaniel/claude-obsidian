"""Recoverable, operation-level vault transactions.

Multi-file filesystem updates cannot be truly atomic on common filesystems.
This module therefore provides a stronger, honest contract: one process-held
mutation lock, precondition hashes, a durable journal, atomic per-file replace,
and deterministic rollback/recovery for the complete operation.
"""

from __future__ import annotations

import errno
import hashlib
import hmac
import json
import os
import re
import stat
import tempfile
import time
import unicodedata
import uuid
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterable, Mapping, Sequence

from .errors import (
    TransactionConflict,
    TransactionError,
    TransactionRecoveryError,
    TransactionValidationError,
)
from .fs_confined import fsync_directory_fd
from .json_utils import strict_json_loads as _strict_json_loads
from .limits import (
    CANONICAL_LEDGER_PATHS,
    MAX_CANONICAL_LEDGER_BYTES,
    MAX_TRANSACTION_RUNTIME_JSON_BYTES,
    ledger_capacity_message,
)
from .locks import (
    build_lock_owner_metadata,
    guard_termination,
    may_reap_lock_owner,
    process_alive as _process_alive,
)
from .paths import (
    RESERVED_WINDOWS_DEVICE_NAMES as _RESERVED_DEVICE_NAMES,
    VaultSelectionError,
    assert_unaliased_directory,
    assert_within,
    canonical,
    directory_open_flags,
    is_name_surrogate,
    is_same_object,
    read_open_flags,
    shown_path,
    supports_confined_dirfd,
)


BUNDLE_SCHEMA = "claude-obsidian.transaction.v1"
RESULT_SCHEMA = "claude-obsidian.transaction-result.v1"
JOURNAL_SCHEMA = "claude-obsidian.transaction-journal.v1"
ACTIVE_STATE_SCHEMA = "claude-obsidian.active-transactions.v1"
ACTIVE_STATE_NAME = "active-transactions.json"
OPERATION_TYPES = {
    "base",
    "save",
    "ingest",
    "autoresearch",
    "fold",
    "canvas",
    "lint-fix",
    "markdown",
    "migration",
    "setup",
    "capture",
    "configuration",
    "generic",
}

# Transaction journals, host locks, derived indexes, queues, and hook state are
# implementation-owned.  A user-authored bundle must never be able to replace
# them, even when it uses the otherwise intentionally broad ``generic`` type.
_RESERVED_WRITE_PATHS = {
    ".git",
    ".vault-meta/active-transactions.json",
    ".vault-meta/transactions",
    ".vault-meta/mutation.lock",
    ".vault-meta/locks",
    ".vault-meta/capture",
    ".vault-meta/chunks",
    ".vault-meta/bm25",
    ".vault-meta/orchestration",
    ".vault-meta/hook.log",
}
_RESERVED_WRITE_PREFIXES = (
    # Process-owned lock and compatibility-lock families.  Prefix matching also
    # protects their quarantine/reaper variants (for example ``.address.lock.d``).
    ".vault-meta/.active-transactions.json",
    ".vault-meta/.address.lock",
    ".vault-meta/.bm25.lock",
    ".vault-meta/.embed-cache.lock",
    ".vault-meta/.tiling.lock",
    ".vault-meta/.transport",
    ".vault-meta/.wiki-lock.meta",
    # Derived cache families and their per-process temporary files.
    ".vault-meta/embed-cache",
    ".vault-meta/tiling-cache",
    ".vault-meta/transport",
)

# Every workflow type has a declared content domain. ``generic`` is
# intentionally wiki-only: an operation type is an authority boundary, not
# merely an audit label.
_WIKI_ONLY_OPERATIONS = {
    "save",
    "lint-fix",
    "markdown",
    "generic",
}
_WIKI_AND_RAW_OPERATIONS = {"ingest", "autoresearch"}
_MANAGED_METADATA_PATHS = {
    ".raw/.manifest.json",
    ".vault-meta/address-counter.txt",
}
_MANAGED_REQUEST_OPERATIONS = {"ingest", "autoresearch"}
# `_index` keeps the catalog from sharing the `index` basename with
# wiki/index.md, so an unqualified `[[index]]` stays unambiguous.
_CANVAS_CATALOG_PATH = "wiki/canvases/_index.md"
_LEGACY_CANVAS_CATALOG_PATH = "wiki/canvases/index.md"
_DIRECT_MANAGED_METADATA_AUTHORITY = {
    ".raw/.manifest.json": {"setup", "migration"},
    ".vault-meta/address-counter.txt": {"setup"},
}
_BOOTSTRAP_COMMON_PATHS = {
    ".claude-obsidian.json",
    ".gitignore",
    ".obsidian/app.json",
    ".obsidian/appearance.json",
    ".obsidian/graph.json",
    ".obsidian/snippets/vault-colors.css",
    ".raw/.manifest.json",
    "inbox/.gitkeep",
    "wiki/hot.md",
    "wiki/index.md",
    "wiki/log.md",
    "wiki/meta/ledgers/claim-ledger.json",
    "wiki/meta/ledgers/source-ledger.json",
    "wiki/overview.md",
}
_SETUP_EXTENSION_PATHS = {
    ".vault-meta/address-counter.txt",
    ".vault-meta/legacy-pages.txt",
    ".vault-meta/tiling-thresholds.json",
}
_POLICY_ROOT_CASE = {
    ".claude-obsidian.json": ".claude-obsidian.json",
    ".git": ".git",
    ".obsidian": ".obsidian",
    ".raw": ".raw",
    ".vault-meta": ".vault-meta",
    "inbox": "inbox",
    "wiki": "wiki",
}
MAX_TRANSACTION_FILE_BYTES = 64 * 1024 * 1024
MAX_TRANSACTION_TOTAL_BYTES = 128 * 1024 * 1024
MAX_TRANSACTION_WRITES = 1024
MAX_TRANSACTION_PATH_BYTES = 1024
MAX_TRANSACTION_BUNDLE_BYTES = (
    MAX_TRANSACTION_TOTAL_BYTES + MAX_TRANSACTION_RUNTIME_JSON_BYTES
)
MAX_TRANSACTION_RUNTIME_ENTRIES = 4096
MAX_PORTABLE_SIBLING_ENTRIES = 100_000
MAX_TRANSACTION_RUNTIME_TREE_ENTRIES = MAX_TRANSACTION_WRITES + 16
MAX_TRANSACTION_RUNTIME_TREE_DEPTH = 1
MAX_RECOVERY_BACKUP_BYTES = MAX_TRANSACTION_FILE_BYTES
MAX_RECOVERY_TOTAL_BACKUP_BYTES = MAX_TRANSACTION_TOTAL_BYTES


def _portable_name_key(value: str) -> str:
    """Return a post-casefold NFC key for cross-platform policy identity."""

    return unicodedata.normalize("NFC", value.casefold())


# Portable-vault write-path rules (enforced on every platform so an inspect
# verdict means the same thing everywhere).  ``:`` names an NTFS alternate data
# stream - invisible to directory enumeration, so the alias audit could never
# see it; the rest are Win32-invalid filename characters.  Mirrors the capture
# layer's filename policy (capture._RESERVED_WINDOWS_NAMES).
_UNPORTABLE_PATH_CHARACTERS = frozenset(':<>|?*"')


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str | None:
    if not path.exists():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def safe_operation_id(value: Any) -> str:
    """Return a filesystem-safe operation ID or fail closed."""

    if not isinstance(value, str) or not value:
        raise TransactionValidationError(
            "INVALID_OPERATION_ID", "operation_id is required"
        )
    allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.")
    if (
        value in {".", ".."}
        or len(value) > 128
        or any(character not in allowed for character in value)
    ):
        raise TransactionValidationError(
            "INVALID_OPERATION_ID", "operation_id contains unsafe characters"
        )
    return value


def _require_operation_type(bundle: Mapping[str, Any]) -> str:
    operation_type = bundle.get("operation_type")
    if not isinstance(operation_type, str) or operation_type not in OPERATION_TYPES:
        raise TransactionValidationError(
            "INVALID_OPERATION_TYPE",
            f"unsupported operation_type: {operation_type!r}; use one of: "
            + ", ".join(sorted(OPERATION_TYPES)),
        )
    return operation_type


def _normalize_vault_path(value: Any, *, existing: bool = False) -> str:
    """Validate the portable lexical form of one vault-relative path.

    ``existing`` relaxes the portability rules for reading a file that is
    already on disk: a non-NFC name (macOS, or a vault synced from one), a
    long path, or a POSIX filename containing a backslash. Confinement and
    the no-follow checks still apply.
    """

    if not isinstance(value, str) or not value:
        raise TransactionValidationError(
            "INVALID_WRITE_PATH", "path must be a non-empty string"
        )
    # A backslash is an ordinary filename character only where it is not a
    # path separator.
    forbidden = ("\x00", "\n", "\r") if existing and os.sep == "/" and not os.altsep else (
        "\x00", "\n", "\r", "\\")
    if any(character in value for character in forbidden):
        raise TransactionValidationError(
            "INVALID_WRITE_PATH", "path contains a control character or backslash"
        )
    parsed = PurePosixPath(value)
    if parsed.is_absolute() or value in {"", "."} or ".." in parsed.parts:
        raise TransactionValidationError(
            "INVALID_WRITE_PATH", f"path must stay in vault: {value}"
        )
    normalized = parsed.as_posix()
    if normalized != value:
        raise TransactionValidationError(
            "NONCANONICAL_WRITE_PATH", f"path must be normalized: {value}"
        )
    if existing:
        return normalized
    if unicodedata.normalize("NFC", normalized) != normalized:
        raise TransactionValidationError(
            "NONCANONICAL_UNICODE_PATH",
            f"path must use NFC Unicode normalization: {value}",
        )
    if len(normalized.encode("utf-8")) > MAX_TRANSACTION_PATH_BYTES:
        raise TransactionValidationError(
            "WRITE_PATH_TOO_LONG",
            f"path exceeds the {MAX_TRANSACTION_PATH_BYTES}-byte portability limit: {value}",
        )
    return normalized


def _assert_portable_write_path(value: str) -> None:
    """Reject NEW write destinations that portable filesystems cannot host.

    Applies only where a plan proposes writes, never to reads of existing
    vault content, so pre-existing files with historically accepted names stay
    readable, indexable, and recoverable.
    """

    if any(character in _UNPORTABLE_PATH_CHARACTERS for character in value):
        # ``:`` names an NTFS alternate data stream, invisible to directory
        # enumeration; the rest are Win32-invalid filename characters.
        raise TransactionValidationError(
            "UNPORTABLE_WRITE_PATH",
            f"path contains a character that is unsafe on portable filesystems: {value}",
        )
    for component in value.split("/"):
        if component in {"", ".", ".."}:
            # Structural defects; _normalize_vault_path owns their error codes.
            continue
        if component.endswith((".", " ")):
            # Win32 strips trailing dots/spaces at the syscall boundary, so such
            # a name silently aliases its stripped form, an alias class the
            # casefold audit cannot observe.  Reject it everywhere.
            raise TransactionValidationError(
                "UNPORTABLE_WRITE_PATH",
                f"path component may not end with a dot or space: {value}",
            )
        if component.split(".", 1)[0].upper() in _RESERVED_DEVICE_NAMES:
            raise TransactionValidationError(
                "UNPORTABLE_WRITE_PATH",
                f"path component is a reserved device name: {value}",
            )


def _safe_vault_path(
    vault_root: Path, value: Any, *, existing: bool = False
) -> tuple[str, Path]:
    """Validate one canonical vault-relative path and reject symlink traversal."""

    normalized = _normalize_vault_path(value, existing=existing)
    parsed = PurePosixPath(normalized)

    root = canonical(vault_root)
    lexical = root.joinpath(*parsed.parts)
    try:
        assert_within(root, lexical)
    except VaultSelectionError as exc:
        raise TransactionValidationError(exc.code, str(exc)) from exc

    cursor = root
    for index, part in enumerate(parsed.parts):
        cursor = cursor / part
        try:
            metadata = cursor.lstat()
        except FileNotFoundError:
            break
        except OSError as exc:
            raise TransactionValidationError(
                "UNSAFE_VAULT_PATH", f"cannot inspect {normalized}: {exc}"
            ) from exc
        if is_name_surrogate(metadata):
            raise TransactionValidationError(
                "SYMLINK_WRITE_PATH",
                f"transaction paths may not traverse symlinks or junctions: {normalized}",
            )
        if index < len(parsed.parts) - 1 and not stat.S_ISDIR(metadata.st_mode):
            raise TransactionValidationError(
                "UNSAFE_VAULT_PATH",
                f"parent component is not a directory: {normalized}",
            )
    return normalized, lexical


def _safe_directory(
    vault_root: Path,
    relative: str,
    *,
    create: bool,
) -> Path:
    """Return a non-symlink runtime directory confined to the vault."""

    normalized, directory = _safe_vault_path(vault_root, relative)
    root = canonical(vault_root)
    cursor = root
    for part in PurePosixPath(normalized).parts:
        cursor = cursor / part
        if not cursor.exists():
            if not create:
                return directory
            try:
                cursor.mkdir()
                _fsync_directory(cursor.parent)
            except FileExistsError:
                pass
            except OSError as exc:
                raise TransactionValidationError(
                    "UNSAFE_RUNTIME_PATH",
                    f"cannot create runtime directory {relative}: {exc}",
                ) from exc
        try:
            metadata = cursor.lstat()
        except OSError as exc:
            raise TransactionValidationError(
                "UNSAFE_RUNTIME_PATH",
                f"cannot inspect runtime directory {relative}: {exc}",
            ) from exc
        if is_name_surrogate(metadata) or not stat.S_ISDIR(metadata.st_mode):
            raise TransactionValidationError(
                "UNSAFE_RUNTIME_PATH",
                f"runtime directory is not a safe directory: {relative}",
            )
        try:
            assert_within(root, cursor)
        except VaultSelectionError as exc:
            raise TransactionValidationError(exc.code, str(exc)) from exc
    return directory


def safe_transactions_root(vault_root: Path | str, *, create: bool = False) -> Path:
    """Return the confined transaction journal directory."""

    directory = _safe_directory(
        canonical(vault_root), ".vault-meta/transactions", create=create
    )
    if create and directory.is_dir():
        os.chmod(directory, 0o700)
    return directory


def _supports_confined_dirfd() -> bool:
    return supports_confined_dirfd()


def _open_parent_directory(
    vault_root: Path,
    relative: str,
    *,
    create: bool,
    root_fd: int | None = None,
    meta_fd: int | None = None,
    existing: bool = False,
) -> tuple[int, str]:
    """Open a target parent from the vault FD without following symlinks."""

    if root_fd is None and not _supports_confined_dirfd():
        # Callers gate on _supports_confined_dirfd(); this backstop turns a
        # future unguarded call into a clean failure instead of AttributeError.
        raise TransactionValidationError(
            "UNSAFE_VAULT_PATH",
            "directory-descriptor traversal is unavailable on this platform",
        )
    normalized = (
        _normalize_vault_path(relative, existing=existing)
        if root_fd is not None
        else _safe_vault_path(vault_root, relative, existing=existing)[0]
    )
    parts = PurePosixPath(normalized).parts
    flags = directory_open_flags()
    if meta_fd is not None and parts[0] == ".vault-meta":
        descriptor = os.dup(meta_fd)
        walk_parts = parts[1:-1]
    else:
        descriptor = (
            os.dup(root_fd)
            if root_fd is not None
            else os.open(canonical(vault_root), flags)
        )
        walk_parts = parts[:-1]
    try:
        for part in walk_parts:
            try:
                child = os.open(part, flags, dir_fd=descriptor)
            except FileNotFoundError:
                if not create:
                    raise
                os.mkdir(part, 0o755, dir_fd=descriptor)
                fsync_directory_fd(descriptor)
                child = os.open(part, flags, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        return descriptor, parts[-1]
    except BaseException:
        os.close(descriptor)
        raise


def _assert_no_existing_portable_alias(
    vault_root: Path,
    relative: str,
    *,
    root_fd: int | None = None,
    meta_fd: int | None = None,
) -> None:
    """Reject an existing sibling whose NFC(casefold) identity aliases a path."""

    normalized = (
        _normalize_vault_path(relative)
        if root_fd is not None
        else _safe_vault_path(vault_root, relative)[0]
    )
    flags = directory_open_flags()
    handle: int | Path
    if root_fd is not None:
        handle = os.dup(root_fd)
    elif _supports_confined_dirfd():
        try:
            handle = os.open(vault_root, flags)
        except FileNotFoundError:
            return
    else:
        # Degraded platforms (native Windows) walk by path.  _safe_vault_path
        # above already rejected symlink/junction components lexically; each
        # directory is re-checked immediately before enumeration below.
        handle = canonical(vault_root)
    try:
        for index, part in enumerate(PurePosixPath(normalized).parts):
            if isinstance(handle, Path):
                try:
                    assert_unaliased_directory(handle)
                except (FileNotFoundError, NotADirectoryError):
                    return
                except OSError as exc:
                    if exc.errno == errno.ELOOP:
                        raise TransactionValidationError(
                            "SYMLINK_WRITE_PATH",
                            f"transaction paths may not traverse symlinks or junctions: {normalized}",
                        ) from exc
                    raise TransactionValidationError(
                        "UNSAFE_VAULT_PATH",
                        f"cannot enumerate siblings for {normalized}: {exc}",
                    ) from exc
            try:
                names: list[str] = []
                with os.scandir(handle) as entries:
                    for entry in entries:
                        names.append(entry.name)
                        if len(names) > MAX_PORTABLE_SIBLING_ENTRIES:
                            raise TransactionValidationError(
                                "VAULT_DIRECTORY_LIMIT",
                                f"directory containing {normalized} exceeds the portable-name audit limit",
                            )
            except FileNotFoundError:
                if isinstance(handle, Path):
                    return
                raise TransactionValidationError(
                    "UNSAFE_VAULT_PATH",
                    f"cannot enumerate siblings for {normalized}: directory vanished",
                ) from None
            except OSError as exc:
                raise TransactionValidationError(
                    "UNSAFE_VAULT_PATH",
                    f"cannot enumerate siblings for {normalized}: {exc}",
                ) from exc
            key = _portable_name_key(part)
            aliases = [name for name in names if _portable_name_key(name) == key]
            if any(name != part for name in aliases):
                alias = next(name for name in aliases if name != part)
                raise TransactionValidationError(
                    "CASEFOLD_PATH_ALIAS",
                    f"vault already contains a portable path alias for {normalized}: {alias}",
                )
            if part not in names or index == len(PurePosixPath(normalized).parts) - 1:
                return
            if isinstance(handle, Path):
                handle = handle / part
                continue
            try:
                if index == 0 and part == ".vault-meta" and meta_fd is not None:
                    child = os.dup(meta_fd)
                else:
                    child = os.open(part, flags, dir_fd=handle)
            except (FileNotFoundError, NotADirectoryError):
                return
            os.close(handle)
            handle = child
    finally:
        if isinstance(handle, int):
            os.close(handle)


def _safe_hash(
    vault_root: Path,
    relative: str,
    *,
    root_fd: int | None = None,
    meta_fd: int | None = None,
    existing: bool = False,
) -> str | None:
    if root_fd is None:
        normalized, path = _safe_vault_path(vault_root, relative, existing=existing)
    else:
        normalized = _normalize_vault_path(relative, existing=existing)
        path = vault_root.joinpath(*PurePosixPath(normalized).parts)
    if root_fd is None and not _supports_confined_dirfd():
        try:
            metadata = path.lstat()
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise TransactionValidationError(
                "UNSAFE_VAULT_PATH", f"cannot inspect {normalized}: {exc}"
            ) from exc
        if not stat.S_ISREG(metadata.st_mode):
            raise TransactionValidationError(
                "UNSAFE_VAULT_PATH",
                f"transaction target is not a regular file: {normalized}",
            )
        flags = read_open_flags()
        try:
            descriptor = os.open(path, flags)
        except OSError as exc:
            raise TransactionValidationError(
                "UNSAFE_VAULT_PATH", f"cannot open {normalized}: {exc}"
            ) from exc
    else:
        try:
            parent_descriptor, leaf = _open_parent_directory(
                vault_root,
                normalized,
                create=False,
                root_fd=root_fd,
                meta_fd=meta_fd,
                existing=existing,
            )
        except FileNotFoundError:
            return None
        try:
            flags = read_open_flags()
            try:
                descriptor = os.open(leaf, flags, dir_fd=parent_descriptor)
            except FileNotFoundError:
                return None
        finally:
            os.close(parent_descriptor)

    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode):
            raise TransactionValidationError(
                "UNSAFE_VAULT_PATH",
                f"transaction target is not a regular file: {normalized}",
            )
        digest = hashlib.sha256()
        with os.fdopen(descriptor, "rb") as handle:
            descriptor = -1
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(block)
        return digest.hexdigest()
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def _safe_file_state(
    vault_root: Path,
    relative: str,
    *,
    max_bytes: int | None = None,
    root_fd: int | None = None,
    meta_fd: int | None = None,
) -> tuple[str | None, int | None]:
    """Read one regular file's digest and permission mode from one descriptor."""

    if root_fd is None:
        normalized, path = _safe_vault_path(vault_root, relative)
    else:
        normalized = _normalize_vault_path(relative)
        path = vault_root.joinpath(*PurePosixPath(normalized).parts)
    descriptor = -1
    parent_descriptor = -1
    try:
        if root_fd is not None or _supports_confined_dirfd():
            try:
                parent_descriptor, leaf = _open_parent_directory(
                    vault_root,
                    normalized,
                    create=False,
                    root_fd=root_fd,
                    meta_fd=meta_fd,
                )
                descriptor = os.open(leaf, read_open_flags(), dir_fd=parent_descriptor)
            except FileNotFoundError:
                return None, None
            except OSError as exc:
                raise TransactionValidationError(
                    "UNSAFE_VAULT_PATH", f"cannot open {normalized}: {exc}"
                ) from exc
        else:
            try:
                metadata = path.lstat()
            except FileNotFoundError:
                return None, None
            if not stat.S_ISREG(metadata.st_mode):
                raise TransactionValidationError(
                    "UNSAFE_VAULT_PATH",
                    f"transaction target is not regular: {normalized}",
                )
            descriptor = os.open(path, read_open_flags())
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode):
            raise TransactionValidationError(
                "UNSAFE_VAULT_PATH", f"transaction target is not regular: {normalized}"
            )
        if max_bytes is not None and before.st_size > max_bytes:
            raise TransactionValidationError(
                "TRANSACTION_FILE_TOO_LARGE",
                f"transaction target exceeds {max_bytes} bytes: {normalized}",
            )
        digest = hashlib.sha256()
        total_bytes = 0
        while True:
            read_size = 1024 * 1024
            if max_bytes is not None:
                read_size = min(read_size, max_bytes + 1 - total_bytes)
            block = os.read(descriptor, read_size)
            if not block:
                break
            total_bytes += len(block)
            if max_bytes is not None and total_bytes > max_bytes:
                raise TransactionValidationError(
                    "TRANSACTION_FILE_TOO_LARGE",
                    f"transaction target exceeds {max_bytes} bytes: {normalized}",
                )
            digest.update(block)
        after = os.fstat(descriptor)
        stable_fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_mode")
        if any(
            getattr(before, field) != getattr(after, field) for field in stable_fields
        ):
            raise TransactionConflict(
                "FILE_CHANGED_DURING_READ",
                f"{normalized} changed while it was inspected",
            )
        return digest.hexdigest(), _portable_file_mode(after.st_mode)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        if parent_descriptor >= 0:
            os.close(parent_descriptor)


def _portable_file_mode(st_mode: int) -> int:
    """Permission bits for plan hashing, normalized on Windows.

    The Windows CRT synthesizes 0o666/0o444 regardless of how the file was
    created, which would make ``approval_sha256`` and the inspect ``modes``
    output differ from every POSIX host for identical content.
    """

    if os.name == "nt":
        return 0o644
    return st_mode & 0o777


def read_vault_regular(
    vault_root: Path | str,
    relative: str,
    *,
    limit: int = 8 * 1024 * 1024,
    missing_ok: bool = True,
    root_fd: int | None = None,
    meta_fd: int | None = None,
    existing: bool = False,
) -> bytes | None:
    """Read one bounded regular file through a no-follow vault-relative path.

    Pass ``existing=True`` for a path enumerated from disk, so a name the
    write rules would refuse (see ``_normalize_vault_path``) stays readable.
    """

    if not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0:
        raise TransactionValidationError(
            "INVALID_READ_LIMIT", "read limit must be positive"
        )
    root = canonical(vault_root)
    if root_fd is None:
        normalized, path = _safe_vault_path(root, relative, existing=existing)
    else:
        normalized = _normalize_vault_path(relative, existing=existing)
        path = root.joinpath(*PurePosixPath(normalized).parts)
    descriptor = -1
    parent_descriptor = -1
    try:
        if root_fd is not None or _supports_confined_dirfd():
            try:
                parent_descriptor, leaf = _open_parent_directory(
                    root,
                    normalized,
                    create=False,
                    root_fd=root_fd,
                    meta_fd=meta_fd,
                    existing=existing,
                )
                descriptor = os.open(leaf, read_open_flags(), dir_fd=parent_descriptor)
            except FileNotFoundError:
                if missing_ok:
                    return None
                raise TransactionValidationError(
                    "VAULT_FILE_MISSING", f"vault file is missing: {normalized}"
                )
            except OSError as exc:
                raise TransactionValidationError(
                    "UNSAFE_VAULT_PATH", f"cannot open {normalized}: {exc}"
                ) from exc
        else:
            try:
                metadata = path.lstat()
            except FileNotFoundError:
                if missing_ok:
                    return None
                raise TransactionValidationError(
                    "VAULT_FILE_MISSING", f"vault file is missing: {normalized}"
                )
            if not stat.S_ISREG(metadata.st_mode):
                raise TransactionValidationError(
                    "UNSAFE_VAULT_PATH", f"vault file is not regular: {normalized}"
                )
            try:
                descriptor = os.open(path, read_open_flags())
            except OSError as exc:
                raise TransactionValidationError(
                    "UNSAFE_VAULT_PATH", f"cannot open {normalized}: {exc}"
                ) from exc

        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode):
            raise TransactionValidationError(
                "UNSAFE_VAULT_PATH", f"vault file is not regular: {normalized}"
            )
        if metadata.st_size > limit:
            raise TransactionValidationError(
                "VAULT_FILE_TOO_LARGE",
                f"vault file has {metadata.st_size} bytes, read limit is {limit}: {normalized}",
            )
        chunks: list[bytes] = []
        total = 0
        while True:
            block = os.read(descriptor, min(1024 * 1024, limit + 1 - total))
            if not block:
                break
            chunks.append(block)
            total += len(block)
            if total > limit:
                raise TransactionValidationError(
                    "VAULT_FILE_TOO_LARGE",
                    f"vault file exceeds read limit: {normalized}",
                )
        return b"".join(chunks)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        if parent_descriptor >= 0:
            os.close(parent_descriptor)


def _ensure_safe_parent(vault_root: Path, relative: str) -> Path:
    parent = PurePosixPath(relative).parent.as_posix()
    if parent == ".":
        return canonical(vault_root)
    return _safe_directory(vault_root, parent, create=True)


def _atomic_vault_write(
    vault_root: Path,
    relative: str,
    data: bytes,
    *,
    mode: int | None,
    root_fd: int | None = None,
    meta_fd: int | None = None,
) -> None:
    """Atomically replace a target through a no-follow vault-relative directory FD."""

    if root_fd is None:
        normalized, target = _safe_vault_path(vault_root, relative)
    else:
        normalized = _normalize_vault_path(relative)
        target = vault_root.joinpath(*PurePosixPath(normalized).parts)
    if root_fd is None and not _supports_confined_dirfd():
        _ensure_safe_parent(vault_root, normalized)
        _safe_vault_path(vault_root, normalized)
        atomic_write(target, data, mode=mode)
        return

    parent_descriptor, leaf = _open_parent_directory(
        vault_root,
        normalized,
        create=True,
        root_fd=root_fd,
        meta_fd=meta_fd,
    )
    temporary = f".{leaf}.txn-{os.getpid()}-{uuid.uuid4().hex}"
    descriptor = -1
    try:
        flags = (
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NOFOLLOW", 0)
        )
        descriptor = os.open(temporary, flags, 0o600, dir_fd=parent_descriptor)
        with os.fdopen(descriptor, "wb") as handle:
            descriptor = -1
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
            os.fchmod(handle.fileno(), mode if mode is not None else 0o600)
        os.replace(
            temporary,
            leaf,
            src_dir_fd=parent_descriptor,
            dst_dir_fd=parent_descriptor,
        )
        fsync_directory_fd(parent_descriptor)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            os.unlink(temporary, dir_fd=parent_descriptor)
        except FileNotFoundError:
            pass
        finally:
            os.close(parent_descriptor)


def _confined_vault_unlink(
    vault_root: Path,
    relative: str,
    *,
    expected_sha256: str,
    root_fd: int | None = None,
    meta_fd: int | None = None,
) -> None:
    """Unlink one regular file without following a swapped parent path.

    Rollback of a create operation must remove only the file that the
    transaction wrote.  On platforms with directory-FD support, both the
    verification and unlink are anchored to a directory opened from the vault
    root.  The fallback repeats all path checks immediately before unlinking.
    """

    if root_fd is None:
        normalized, target = _safe_vault_path(vault_root, relative)
    else:
        normalized = _normalize_vault_path(relative)
        target = vault_root.joinpath(*PurePosixPath(normalized).parts)
    if root_fd is None and not _supports_confined_dirfd():
        metadata = target.lstat()
        if not stat.S_ISREG(metadata.st_mode):
            raise TransactionRecoveryError(
                "ROLLBACK_TARGET_CHANGED",
                f"rollback target is not a regular file: {normalized}",
            )
        if (
            _safe_hash(vault_root, normalized, root_fd=root_fd, meta_fd=meta_fd)
            != expected_sha256
        ):
            raise TransactionRecoveryError(
                "ROLLBACK_TARGET_CHANGED",
                f"rollback target bytes changed: {normalized}",
            )
        _safe_vault_path(vault_root, normalized)
        repeated = target.lstat()
        if not stat.S_ISREG(repeated.st_mode) or (repeated.st_dev, repeated.st_ino) != (
            metadata.st_dev,
            metadata.st_ino,
        ):
            raise TransactionRecoveryError(
                "ROLLBACK_TARGET_CHANGED",
                f"rollback target changed during verification: {normalized}",
            )
        target.unlink()
        _fsync_directory(target.parent)
        return

    try:
        parent_descriptor, leaf = _open_parent_directory(
            vault_root,
            normalized,
            create=False,
            root_fd=root_fd,
            meta_fd=meta_fd,
        )
    except (FileNotFoundError, OSError) as exc:
        raise TransactionRecoveryError(
            "ROLLBACK_TARGET_CHANGED",
            f"rollback parent changed for {normalized}: {exc}",
        ) from exc
    descriptor = -1
    try:
        flags = read_open_flags()
        try:
            descriptor = os.open(leaf, flags, dir_fd=parent_descriptor)
        except OSError as exc:
            raise TransactionRecoveryError(
                "ROLLBACK_TARGET_CHANGED",
                f"cannot open rollback target {normalized}: {exc}",
            ) from exc
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode):
            raise TransactionRecoveryError(
                "ROLLBACK_TARGET_CHANGED",
                f"rollback target is not a regular file: {normalized}",
            )
        digest = hashlib.sha256()
        with os.fdopen(descriptor, "rb") as handle:
            descriptor = -1
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(block)
        if digest.hexdigest() != expected_sha256:
            raise TransactionRecoveryError(
                "ROLLBACK_TARGET_CHANGED",
                f"rollback target bytes changed: {normalized}",
            )
        current = os.stat(leaf, dir_fd=parent_descriptor, follow_symlinks=False)
        if not stat.S_ISREG(current.st_mode) or (current.st_dev, current.st_ino) != (
            opened.st_dev,
            opened.st_ino,
        ):
            raise TransactionRecoveryError(
                "ROLLBACK_TARGET_CHANGED",
                f"rollback target changed during verification: {normalized}",
            )
        os.unlink(leaf, dir_fd=parent_descriptor)
        fsync_directory_fd(parent_descriptor)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        os.close(parent_descriptor)


def _json_bytes(value: Any) -> bytes:
    return (
        json.dumps(
            value,
            indent=2,
            sort_keys=True,
            ensure_ascii=False,
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")


def bundle_sha256(value: Any) -> str:
    """Return the canonical approval hash for a transaction bundle."""

    return sha256_bytes(
        json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    )


def _canonical_json_hash(value: Any) -> str:
    return bundle_sha256(value)


def _prepared_projection(writes: Iterable[PreparedWrite]) -> list[dict[str, Any]]:
    return [
        {
            "path": write.relative_path,
            "write_mode": write.mode,
            "original_sha256": write.original_sha256,
            "original_mode": write.original_mode,
            "new_sha256": write.content_sha256,
            "new_mode": write.new_mode,
        }
        for write in writes
    ]


def _identity_from_stat(value: os.stat_result) -> dict[str, Any]:
    return {
        "state": "existing",
        "device": value.st_dev,
        "inode": value.st_ino,
    }


def _assert_no_portable_vault_leaf_alias_at(
    parent: int | Path,
    leaf: str,
    *,
    self_lstat: os.stat_result | None = None,
) -> None:
    try:
        leaf_size = len(leaf.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise TransactionValidationError(
            "INVALID_VAULT_ROOT_NAME",
            "vault root name must be a bounded NFC portable path component",
        ) from exc
    if (
        not leaf
        or leaf in {".", ".."}
        or unicodedata.normalize("NFC", leaf) != leaf
        or leaf_size > 255
        or any(ord(character) < 32 or ord(character) == 127 for character in leaf)
    ):
        raise TransactionValidationError(
            "INVALID_VAULT_ROOT_NAME",
            "vault root name must be a bounded NFC portable path component",
        )
    count = 0
    try:
        with os.scandir(parent) as entries:
            for entry in entries:
                count += 1
                if count > MAX_PORTABLE_SIBLING_ENTRIES:
                    raise TransactionValidationError(
                        "VAULT_DIRECTORY_LIMIT",
                        "vault parent exceeds the portable-name audit limit",
                    )
                if entry.name != leaf and _portable_name_key(
                    entry.name
                ) == _portable_name_key(leaf):
                    if self_lstat is not None and _is_leaf_itself(
                        parent, entry.name, self_lstat
                    ):
                        # On case-insensitive filesystems (APFS, NTFS) the
                        # on-disk spelling of the vault itself can differ from
                        # the spelling the caller typed; that is the same
                        # object, not an alias.
                        continue
                    raise TransactionValidationError(
                        "CASEFOLD_PATH_ALIAS",
                        f"vault parent already contains a portable alias for {leaf}: {entry.name}",
                    )
    except OSError as exc:
        raise TransactionValidationError(
            "UNSAFE_VAULT_IDENTITY", f"cannot enumerate vault parent: {exc}"
        ) from exc


def _is_leaf_itself(parent: int | Path, name: str, self_lstat: os.stat_result) -> bool:
    """True when a differently spelled sibling entry IS the vault object.

    Deliberate tolerance: two directory entries naming the same object (a
    case-insensitive volume's single entry, or a same-parent bind mount) are
    one vault, so treating them as a CASEFOLD_PATH_ALIAS would reject the
    vault itself.  Distinct objects (including a junction pointing at the
    vault, whose reparse point lstats with its own identity) still flag.
    """

    try:
        if isinstance(parent, int):
            entry_stat = os.lstat(name, dir_fd=parent)
        else:
            entry_stat = os.lstat(parent / name)
    except OSError:
        return False
    return is_same_object(entry_stat, self_lstat)


def _assert_no_portable_vault_root_alias(vault_root: Path) -> None:
    # No self_lstat here: on case-insensitive filesystems os.lstat(vault_root)
    # resolves ANY casing, so for an absent root (init) it would misidentify
    # an alien same-key sibling as "the vault itself" and skip the rejection.
    # The self-entry skip is safe only where the vault object is already
    # descriptor-pinned (the MutationLock call sites).  Native Windows does
    # not need it here because canonical() case-normalizes existing paths.
    if _supports_confined_dirfd():
        try:
            parent_fd = os.open(vault_root.parent, directory_open_flags())
        except OSError as exc:
            raise TransactionValidationError(
                "UNSAFE_VAULT_IDENTITY", f"cannot pin vault parent: {exc}"
            ) from exc
        try:
            _assert_no_portable_vault_leaf_alias_at(parent_fd, vault_root.name)
        finally:
            os.close(parent_fd)
        return
    parent = canonical(vault_root).parent
    try:
        assert_unaliased_directory(parent)
    except OSError as exc:
        raise TransactionValidationError(
            "UNSAFE_VAULT_IDENTITY", f"cannot pin vault parent: {exc}"
        ) from exc
    _assert_no_portable_vault_leaf_alias_at(parent, vault_root.name)


def _path_mode_identity(vault: Path) -> dict[str, Any]:
    """Identity for degraded (non-dirfd) platforms, from lstat alone.

    Never opens a directory: the Windows CRT refuses ``os.open`` on
    directories regardless of flags.
    """

    try:
        value = assert_unaliased_directory(vault)
    except FileNotFoundError:
        parent = vault.parent
        try:
            parent_stat = assert_unaliased_directory(parent)
        except OSError as exc:
            raise TransactionValidationError(
                "UNSAFE_VAULT_IDENTITY", f"cannot identify vault directory: {exc}"
            ) from exc
        _require_stable_identity(parent_stat, parent)
        _assert_no_portable_vault_leaf_alias_at(parent, vault.name)
        try:
            os.lstat(vault)
        except FileNotFoundError:
            return {
                "state": "absent",
                "parent_device": parent_stat.st_dev,
                "parent_inode": parent_stat.st_ino,
                "leaf": vault.name,
            }
        except OSError as exc:
            raise TransactionValidationError(
                "UNSAFE_VAULT_IDENTITY", f"cannot identify vault directory: {exc}"
            ) from exc
        raise TransactionValidationError(
            "VAULT_IDENTITY_CHANGED", "vault appeared while its identity was read"
        )
    except OSError as exc:
        if exc.errno == errno.ENOTDIR:
            raise TransactionValidationError(
                "VAULT_NOT_DIRECTORY", f"vault is not a directory: {shown_path(vault)}"
            ) from exc
        raise TransactionValidationError(
            "UNSAFE_VAULT_IDENTITY", f"cannot identify vault directory: {exc}"
        ) from exc
    _require_stable_identity(value, vault)
    return _identity_from_stat(value)


def _require_stable_identity(value: os.stat_result, path: Path) -> None:
    if value.st_ino == 0:
        raise TransactionValidationError(
            "UNSAFE_VAULT_IDENTITY",
            f"filesystem does not expose stable file identity for {path} "
            "(FAT/exFAT/some network shares); use an NTFS volume or WSL",
        )


def _vault_object_identity(
    vault_root: Path | str, *, root_fd: int | None = None
) -> dict[str, Any]:
    """Return a stable identity for an existing vault or its absent-root slot."""

    vault = canonical(vault_root)
    if root_fd is not None:
        return _identity_from_stat(os.fstat(root_fd))
    if not _supports_confined_dirfd():
        return _path_mode_identity(vault)
    try:
        descriptor = os.open(
            vault,
            os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
        )
    except FileNotFoundError:
        parent = vault.parent
        parent_fd = os.open(
            parent,
            os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
        )
        try:
            parent_stat = os.fstat(parent_fd)
            _assert_no_portable_vault_leaf_alias_at(parent_fd, vault.name)
            try:
                os.stat(vault.name, dir_fd=parent_fd, follow_symlinks=False)
            except FileNotFoundError:
                return {
                    "state": "absent",
                    "parent_device": parent_stat.st_dev,
                    "parent_inode": parent_stat.st_ino,
                    "leaf": vault.name,
                }
            raise TransactionValidationError(
                "VAULT_IDENTITY_CHANGED", "vault appeared while its identity was read"
            )
        finally:
            os.close(parent_fd)
    except OSError as exc:
        raise TransactionValidationError(
            "UNSAFE_VAULT_IDENTITY", f"cannot identify vault directory: {exc}"
        ) from exc
    try:
        value = os.fstat(descriptor)
        if not stat.S_ISDIR(value.st_mode):
            raise TransactionValidationError(
                "VAULT_NOT_DIRECTORY", f"vault is not a directory: {shown_path(vault)}"
            )
        return _identity_from_stat(value)
    finally:
        os.close(descriptor)


def _valid_existing_vault_identity(value: Mapping[str, Any]) -> bool:
    return (
        set(value) == {"state", "device", "inode"}
        and value.get("state") == "existing"
        and isinstance(value.get("device"), int)
        and not isinstance(value.get("device"), bool)
        and isinstance(value.get("inode"), int)
        and not isinstance(value.get("inode"), bool)
    )


def _valid_absent_vault_identity(value: Mapping[str, Any], *, leaf: str) -> bool:
    return (
        set(value) == {"state", "parent_device", "parent_inode", "leaf"}
        and value.get("state") == "absent"
        and value.get("leaf") == leaf
        and isinstance(value.get("parent_device"), int)
        and not isinstance(value.get("parent_device"), bool)
        and isinstance(value.get("parent_inode"), int)
        and not isinstance(value.get("parent_inode"), bool)
    )


def plan_approval_sha256(
    vault_root: Path | str,
    expanded_bundle: Mapping[str, Any],
    prepared_writes: Iterable[PreparedWrite],
    *,
    vault_label: str | None = None,
    vault_identity: Mapping[str, Any] | None = None,
) -> str:
    """Bind a reviewed operation, vault, bytes, and file modes together."""

    return bundle_sha256(
        {
            "schema": "claude-obsidian.plan-approval.v3",
            "vault_root": vault_label
            if vault_label is not None
            else str(canonical(vault_root)),
            "vault_identity": dict(vault_identity)
            if vault_identity is not None
            else _vault_object_identity(vault_root),
            "expanded_bundle_sha256": _canonical_json_hash(expanded_bundle),
            "prepared_writes": _prepared_projection(prepared_writes),
        }
    )


def _fsync_directory(path: Path) -> None:
    if os.name == "nt":
        return
    try:
        descriptor = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        fsync_directory_fd(descriptor)
    finally:
        os.close(descriptor)


def atomic_write(path: Path, data: bytes, *, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temp_name = tempfile.mkstemp(
        prefix=f".{path.name}.txn-", dir=path.parent
    )
    temp = Path(temp_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if mode is not None:
            os.chmod(temp, mode)
        os.replace(temp, path)
        _fsync_directory(path.parent)
    finally:
        temp.unlink(missing_ok=True)


def atomic_json(path: Path, value: Any) -> None:
    atomic_write(path, _json_bytes(value))


class _LockIdentityChanged(RuntimeError):
    """A pinned lock directory no longer owns its public parent entry."""


def _require_lock_dirfd_support() -> None:
    """Fail closed unless the host supplies the dirfd primitives locks need.

    WSL/Linux and supported macOS Python builds provide this set.  Native
    Windows does not, so callers must use WSL rather than silently falling back
    to path-based lock operations that can follow a concurrently swapped alias.
    """

    required = (os.open, os.mkdir, os.stat, os.unlink, os.rmdir, os.rename)
    if (
        os.name == "nt"
        or not getattr(os, "O_DIRECTORY", 0)
        or not getattr(os, "O_NOFOLLOW", 0)
        or any(function not in os.supports_dir_fd for function in required)
        or os.stat not in os.supports_follow_symlinks
    ):
        raise _PlatformConfinementUnavailable(
            errno.ENOTSUP,
            "directory-descriptor lock confinement requires WSL/Linux or supported macOS",
        )


_UNSUPPORTED_PLATFORM_MESSAGE = (
    "vault writes require directory-descriptor confinement (WSL/Linux or "
    "supported macOS); on native Windows run this command inside WSL; "
    "read-only inspection and dry-runs work natively; if WSL itself "
    "misbehaves, see docs/windows-wsl.md"
)


class _PlatformConfinementUnavailable(OSError):
    """ENOTSUP raised by the platform capability gate itself.

    Distinct type so callers can map exactly this condition to
    UNSUPPORTED_PLATFORM without also swallowing a genuine EOPNOTSUPP that a
    filesystem returns on an otherwise supported host (Linux aliases the two
    errno values).
    """


def _require_write_platform() -> None:
    """Refuse vault mutation on hosts without dirfd confinement, cleanly.

    Called before any side effect (directory creation, backup staging) so a
    refused ``--apply`` leaves nothing behind.
    """

    try:
        _require_lock_dirfd_support()
    except _PlatformConfinementUnavailable as exc:
        raise TransactionValidationError(
            "UNSUPPORTED_PLATFORM", _UNSUPPORTED_PLATFORM_MESSAGE
        ) from exc


def _open_lock_parent_fd(
    vault_root: Path,
    components: tuple[str, ...],
    *,
    create: bool,
) -> int:
    """Open a runtime directory chain without following any component alias."""

    root_fd = _open_lock_root_fd(vault_root)
    try:
        return _open_lock_parent_from_root_fd(root_fd, components, create=create)
    finally:
        os.close(root_fd)


def _open_lock_root_fd(vault_root: Path) -> int:
    """Pin the canonical vault directory itself without following an alias."""

    _require_lock_dirfd_support()
    flags = (
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    return os.open(canonical(vault_root), flags)


def _open_lock_parent_from_root_fd(
    root_fd: int,
    components: tuple[str, ...],
    *,
    create: bool,
) -> int:
    """Walk a runtime directory chain from a retained vault-root descriptor."""

    flags = (
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    current = os.dup(root_fd)
    try:
        for component in components:
            if create:
                try:
                    os.mkdir(component, mode=0o700, dir_fd=current)
                    fsync_directory_fd(current)
                except FileExistsError:
                    pass
            following = os.open(component, flags, dir_fd=current)
            os.close(current)
            current = following
        return current
    except BaseException:
        os.close(current)
        raise


def _try_vault_advisory_lock(root_fd: int) -> bool:
    """Try to serialize the vault inode across runtime namespace replacement."""

    try:
        fcntl_module = __import__("fcntl")
        lock_ex = int(getattr(fcntl_module, "LOCK_EX"))
        lock_nb = int(getattr(fcntl_module, "LOCK_NB"))
        flock = getattr(fcntl_module, "flock")
    except (ImportError, AttributeError, TypeError, ValueError) as exc:
        raise OSError(
            errno.ENOTSUP,
            "process-lifetime vault locking requires fcntl.flock on WSL/Linux or macOS",
        ) from exc
    try:
        flock(root_fd, lock_ex | lock_nb)
    except OSError as exc:
        if exc.errno in {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK}:
            return False
        raise
    return True


def _release_vault_advisory_lock(root_fd: int) -> None:
    """Release an advisory lock previously acquired on the vault descriptor."""

    try:
        fcntl_module = __import__("fcntl")
        flock = getattr(fcntl_module, "flock")
        lock_un = int(getattr(fcntl_module, "LOCK_UN"))
        flock(root_fd, lock_un)
    except (ImportError, AttributeError, OSError, TypeError, ValueError):
        # Closing the final open file description also releases flock.  The
        # explicit unlock is best-effort so release cannot leak descriptors.
        pass


def _open_lock_directory_at(parent_fd: int, name: str) -> int:
    """Open one lock directory relative to its already pinned parent."""

    flags = (
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    return os.open(name, flags, dir_fd=parent_fd)


def _lock_entry_matches(parent_fd: int, name: str, lock_fd: int) -> bool:
    """Return whether ``name`` still denotes the pinned directory."""

    try:
        entry = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        pinned = os.fstat(lock_fd)
    except OSError:
        return False
    return (
        stat.S_ISDIR(entry.st_mode)
        and entry.st_dev == pinned.st_dev
        and entry.st_ino == pinned.st_ino
    )


def _read_lock_owner_at(
    lock_fd: int, *, limit: int = 64 * 1024
) -> dict[str, Any] | None:
    """Read a bounded regular owner record through a pinned lock descriptor."""

    try:
        before = os.stat("owner.json", dir_fd=lock_fd, follow_symlinks=False)
    except OSError:
        return None
    if not stat.S_ISREG(before.st_mode) or before.st_size > limit:
        return None
    flags = (
        os.O_RDONLY
        | os.O_NOFOLLOW
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        descriptor = os.open("owner.json", flags, dir_fd=lock_fd)
        opened = os.fstat(descriptor)
        if (
            not stat.S_ISREG(opened.st_mode)
            or opened.st_dev != before.st_dev
            or opened.st_ino != before.st_ino
            or opened.st_size > limit
        ):
            os.close(descriptor)
            return None
        with os.fdopen(descriptor, "rb") as handle:
            raw = handle.read(limit + 1)
        if len(raw) > limit:
            return None
        value = _strict_json_loads(raw.decode("utf-8"))
        return value if isinstance(value, dict) else None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None


def _write_lock_owner_at(lock_fd: int, value: Mapping[str, Any]) -> None:
    """Atomically install an owner record inside a pinned lock directory."""

    raw = _json_bytes(dict(value))
    temporary = f".owner.json.tmp-{os.getpid()}-{uuid.uuid4().hex}"
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | os.O_NOFOLLOW
        | getattr(os, "O_CLOEXEC", 0)
    )
    descriptor = os.open(temporary, flags, 0o600, dir_fd=lock_fd)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            descriptor = -1
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.rename(
            temporary,
            "owner.json",
            src_dir_fd=lock_fd,
            dst_dir_fd=lock_fd,
        )
        fsync_directory_fd(lock_fd)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            os.unlink(temporary, dir_fd=lock_fd)
        except FileNotFoundError:
            pass


def _remove_lock_directory_at(
    parent_fd: int,
    name: str,
    lock_fd: int,
    *,
    close_before_rmdir: Callable[[], None] | None = None,
) -> None:
    """Remove only the pinned lock and never a replacement at its public name."""

    if not _lock_entry_matches(parent_fd, name, lock_fd):
        raise _LockIdentityChanged(f"lock directory identity changed: {name}")
    try:
        os.unlink("owner.json", dir_fd=lock_fd)
    except FileNotFoundError:
        pass
    fsync_directory_fd(lock_fd)
    if not _lock_entry_matches(parent_fd, name, lock_fd):
        raise _LockIdentityChanged(f"lock directory identity changed: {name}")
    if close_before_rmdir is not None:
        close_before_rmdir()
    os.rmdir(name, dir_fd=parent_fd)
    fsync_directory_fd(parent_fd)


@dataclass
class MutationLock:
    vault_root: Path
    timeout: float = 10.0
    stale_after: float = 3600.0
    poll_interval: float = 0.05
    force_stale_lock: bool = False
    expected_root_parent_identity: Mapping[str, Any] | None = None
    expected_vault_identity: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        self.vault_root = canonical(self.vault_root)
        self.path = self.vault_root / ".vault-meta" / "mutation.lock"
        self.token = uuid.uuid4().hex
        self.acquired = False
        self._root_parent_fd: int | None = None
        self._root_name = self.vault_root.name or "."
        self._root_fd: int | None = None
        self._parent_fd: int | None = None
        self._lock_fd: int | None = None
        self._advisory_locked = False

    @property
    def owner_path(self) -> Path:
        return self.path / "owner.json"

    def _owner(self, lock_fd: int) -> dict[str, Any] | None:
        return _read_lock_owner_at(lock_fd)

    def _may_reap(self, now: float, lock_fd: int) -> bool:
        return may_reap_lock_owner(
            self._owner(lock_fd),
            now=now,
            lock_fd=lock_fd,
            stale_after=self.stale_after,
            force_stale_lock=self.force_stale_lock,
            root_fd=self._root_fd,
            caller_holds_flock=self._advisory_locked,
            alive_checker=_process_alive,
        )

    def duplicate_parent_fd(self) -> int:
        """Duplicate the exact held ``.vault-meta`` namespace for a child lock."""

        if not self.acquired or self._parent_fd is None:
            raise TransactionError(
                "LOCK_NOT_HELD",
                "mutation lock parent is unavailable outside a held lock",
            )
        return os.dup(self._parent_fd)

    def duplicate_root_fd(self) -> int:
        """Duplicate the exact held vault-root namespace for target operations."""

        if not self.acquired or self._root_fd is None:
            raise TransactionError(
                "LOCK_NOT_HELD",
                "vault root is unavailable outside a held mutation lock",
            )
        return os.dup(self._root_fd)

    def open_metadata_dir_fd(self, relative: str, *, create: bool = False) -> int:
        """Open a no-follow directory below the exact held metadata namespace."""

        if not self.acquired or self._parent_fd is None:
            raise TransactionError(
                "LOCK_NOT_HELD",
                "metadata runtime is unavailable outside a held mutation lock",
            )
        normalized = _normalize_vault_path(relative)
        components = PurePosixPath(normalized).parts
        try:
            return _open_lock_parent_from_root_fd(
                self._parent_fd, components, create=create
            )
        except OSError as exc:
            raise TransactionValidationError(
                "UNSAFE_RUNTIME_PATH",
                f"cannot open confined metadata directory {normalized}: {exc}",
            ) from exc

    def assert_runtime_namespace_current(self) -> None:
        """Fail if the public metadata entry no longer names the pinned parent."""

        if (
            not self.acquired
            or self._root_fd is None
            or self._parent_fd is None
            or not _lock_entry_matches(self._root_fd, ".vault-meta", self._parent_fd)
        ):
            raise TransactionError(
                "RUNTIME_NAMESPACE_CHANGED",
                "the vault .vault-meta namespace changed while the mutation lock was held",
            )

    def assert_vault_root_current(self) -> None:
        """Fail if the public vault entry no longer names the pinned root inode."""

        public_matches = False
        if self._root_fd is not None:
            try:
                public = os.stat(self.vault_root, follow_symlinks=False)
                pinned = os.fstat(self._root_fd)
                public_matches = (
                    stat.S_ISDIR(public.st_mode)
                    and public.st_dev == pinned.st_dev
                    and public.st_ino == pinned.st_ino
                )
            except OSError:
                pass
        if (
            not self.acquired
            or self._root_parent_fd is None
            or self._root_fd is None
            or not public_matches
            or not _lock_entry_matches(
                self._root_parent_fd, self._root_name, self._root_fd
            )
        ):
            raise TransactionError(
                "VAULT_NAMESPACE_CHANGED",
                "the selected vault root changed while the mutation lock was held",
            )
        try:
            assert self._root_parent_fd is not None
            _assert_no_portable_vault_leaf_alias_at(
                self._root_parent_fd,
                self._root_name,
                self_lstat=os.fstat(self._root_fd),
            )
        except TransactionValidationError as exc:
            raise TransactionError(
                "VAULT_NAMESPACE_CHANGED",
                "the selected vault root gained a portable sibling alias",
            ) from exc

    def _close_descriptors(self) -> None:
        if self._lock_fd is not None:
            os.close(self._lock_fd)
            self._lock_fd = None
        if self._parent_fd is not None:
            os.close(self._parent_fd)
            self._parent_fd = None
        if self._root_fd is not None:
            if self._advisory_locked:
                _release_vault_advisory_lock(self._root_fd)
                self._advisory_locked = False
            os.close(self._root_fd)
            self._root_fd = None
        if self._root_parent_fd is not None:
            os.close(self._root_parent_fd)
            self._root_parent_fd = None

    def acquire(self) -> None:
        if self.acquired:
            return
        deadline = time.monotonic() + max(0.0, self.timeout)
        try:
            root_fd = _open_lock_root_fd(self.vault_root)
        except OSError as exc:
            if isinstance(exc, _PlatformConfinementUnavailable):
                raise TransactionValidationError(
                    "UNSUPPORTED_PLATFORM", _UNSUPPORTED_PLATFORM_MESSAGE
                ) from exc
            if exc.errno in {errno.ELOOP, errno.ENOTDIR}:
                raise TransactionValidationError(
                    "SYMLINK_WRITE_PATH",
                    f"vault root is not a confined directory: {exc}",
                ) from exc
            raise TransactionError(
                "LOCK_FAILED", f"cannot pin vault root: {exc}"
            ) from exc
        self._root_fd = root_fd
        root_parent_flags = (
            os.O_RDONLY
            | os.O_DIRECTORY
            | os.O_NOFOLLOW
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NONBLOCK", 0)
        )
        try:
            self._root_parent_fd = os.open(self.vault_root.parent, root_parent_flags)
        except OSError as exc:
            self._close_descriptors()
            raise TransactionError(
                "LOCK_FAILED", f"cannot pin vault-root parent: {exc}"
            ) from exc
        if not _lock_entry_matches(self._root_parent_fd, self._root_name, root_fd):
            self._close_descriptors()
            raise TransactionError(
                "LOCK_FAILED", "vault root changed while its descriptor was acquired"
            )
        try:
            _assert_no_portable_vault_leaf_alias_at(
                self._root_parent_fd,
                self._root_name,
                self_lstat=os.fstat(root_fd),
            )
        except TransactionValidationError:
            self._close_descriptors()
            raise
        if self.expected_vault_identity is not None:
            expected_vault = self.expected_vault_identity
            pinned_root = os.fstat(root_fd)
            if (
                not _valid_existing_vault_identity(expected_vault)
                or expected_vault["device"] != pinned_root.st_dev
                or expected_vault["inode"] != pinned_root.st_ino
            ):
                self._close_descriptors()
                raise TransactionValidationError(
                    "PLAN_CHANGED",
                    "the selected vault object changed before locking",
                )
        if self.expected_root_parent_identity is not None:
            expected = self.expected_root_parent_identity
            parent = os.fstat(self._root_parent_fd)
            if (
                not _valid_absent_vault_identity(expected, leaf=self._root_name)
                or expected["parent_device"] != parent.st_dev
                or expected["parent_inode"] != parent.st_ino
            ):
                self._close_descriptors()
                raise TransactionValidationError(
                    "PLAN_CHANGED",
                    "the reviewed vault parent/leaf slot changed before locking",
                )
        self.path = self.vault_root / ".vault-meta" / "mutation.lock"
        try:
            while True:
                try:
                    advisory_acquired = _try_vault_advisory_lock(root_fd)
                except OSError as exc:
                    raise TransactionError(
                        "LOCK_FAILED", f"cannot acquire vault advisory lock: {exc}"
                    ) from exc
                if advisory_acquired:
                    break
                if time.monotonic() >= deadline:
                    raise TransactionConflict(
                        "LOCK_TIMEOUT",
                        "vault mutation lock is held (owner pid=unknown)",
                    )
                time.sleep(self.poll_interval)
            self._advisory_locked = True
            try:
                parent_fd = _open_lock_parent_from_root_fd(
                    root_fd, (".vault-meta",), create=True
                )
            except OSError as exc:
                if exc.errno in {errno.ELOOP, errno.ENOTDIR}:
                    raise TransactionValidationError(
                        "SYMLINK_WRITE_PATH",
                        f"mutation lock runtime is not a confined directory: {exc}",
                    ) from exc
                raise TransactionError(
                    "LOCK_FAILED", f"cannot pin mutation lock parent: {exc}"
                ) from exc
            self._parent_fd = parent_fd
            while True:
                try:
                    os.mkdir("mutation.lock", mode=0o700, dir_fd=parent_fd)
                    fsync_directory_fd(parent_fd)
                except FileExistsError:
                    observed_owner: dict[str, Any] = {}
                    try:
                        existing_fd = _open_lock_directory_at(
                            parent_fd, "mutation.lock"
                        )
                    except FileNotFoundError:
                        continue
                    except OSError:
                        existing_fd = None
                    if existing_fd is not None:
                        existing_closed = False
                        try:
                            observed_owner = self._owner(existing_fd) or {}
                            if self._may_reap(time.time(), existing_fd):
                                if not _lock_entry_matches(
                                    parent_fd, "mutation.lock", existing_fd
                                ):
                                    raise TransactionError(
                                        "LOCK_OWNERSHIP_LOST",
                                        "mutation lock changed during stale-lock inspection",
                                    )
                                quarantine_name = f"mutation.lock.reaping-{os.getpid()}-{uuid.uuid4().hex}"
                                os.rename(
                                    "mutation.lock",
                                    quarantine_name,
                                    src_dir_fd=parent_fd,
                                    dst_dir_fd=parent_fd,
                                )
                                if not _lock_entry_matches(
                                    parent_fd, quarantine_name, existing_fd
                                ):
                                    raise TransactionError(
                                        "LOCK_OWNERSHIP_LOST",
                                        "mutation lock changed during stale-lock quarantine",
                                    )

                                def _close_existing() -> None:
                                    nonlocal existing_closed
                                    if not existing_closed:
                                        existing_closed = True
                                        os.close(existing_fd)

                                try:
                                    _remove_lock_directory_at(
                                        parent_fd,
                                        quarantine_name,
                                        existing_fd,
                                        close_before_rmdir=_close_existing,
                                    )
                                except _LockIdentityChanged as exc:
                                    raise TransactionError(
                                        "LOCK_OWNERSHIP_LOST",
                                        "mutation lock quarantine changed before removal",
                                    ) from exc
                                except OSError:
                                    # Unexpected contents remain confined under a unique
                                    # quarantine name; they are never traversed recursively.
                                    pass
                                continue
                        finally:
                            if not existing_closed:
                                os.close(existing_fd)
                    if time.monotonic() >= deadline:
                        raise TransactionConflict(
                            "LOCK_TIMEOUT",
                            "vault mutation lock is held "
                            f"(owner pid={observed_owner.get('pid', 'unknown')})",
                        )
                    time.sleep(self.poll_interval)
                    continue
                except OSError as exc:
                    raise TransactionError(
                        "LOCK_FAILED", f"cannot create mutation lock: {exc}"
                    ) from exc

                try:
                    lock_fd = _open_lock_directory_at(parent_fd, "mutation.lock")
                except OSError as exc:
                    raise TransactionError(
                        "LOCK_FAILED", f"cannot pin newly created mutation lock: {exc}"
                    ) from exc
                self._lock_fd = lock_fd
                if not _lock_entry_matches(parent_fd, "mutation.lock", lock_fd):
                    raise TransactionError(
                        "LOCK_OWNERSHIP_LOST",
                        "new mutation lock was concurrently replaced",
                    )
                owner = build_lock_owner_metadata(
                    schema="claude-obsidian.mutation-lock.v1",
                    token=self.token,
                    root_fd=root_fd,
                    flock_held=self._advisory_locked,
                )
                def _close_lock_fd() -> None:
                    if self._lock_fd is not None:
                        os.close(self._lock_fd)
                        self._lock_fd = None

                try:
                    _write_lock_owner_at(lock_fd, owner)
                except Exception:
                    try:
                        _remove_lock_directory_at(
                            parent_fd,
                            "mutation.lock",
                            lock_fd,
                            close_before_rmdir=_close_lock_fd,
                        )
                    except (OSError, _LockIdentityChanged):
                        pass
                    raise
                self.acquired = True
                return
        except BaseException:
            if not self.acquired:
                self._close_descriptors()
            raise

    def release(self) -> None:
        if not self.acquired:
            return
        parent_fd, lock_fd = self._parent_fd, self._lock_fd
        try:
            if parent_fd is None or lock_fd is None:
                raise TransactionError(
                    "LOCK_OWNERSHIP_LOST", "mutation lock descriptors were lost"
                )
            owner = self._owner(lock_fd)
            if owner is None or not hmac.compare_digest(
                str(owner.get("token", "")), self.token
            ):
                raise TransactionError(
                    "LOCK_OWNERSHIP_LOST", "mutation lock owner changed before release"
                )

            def _close_lock_fd() -> None:
                if self._lock_fd is not None:
                    os.close(self._lock_fd)
                    self._lock_fd = None

            try:
                _remove_lock_directory_at(
                    parent_fd,
                    "mutation.lock",
                    lock_fd,
                    close_before_rmdir=_close_lock_fd,
                )
            except _LockIdentityChanged as exc:
                raise TransactionError(
                    "LOCK_OWNERSHIP_LOST", "mutation lock path changed before release"
                ) from exc
            except OSError as exc:
                raise TransactionError(
                    "LOCK_RELEASE_FAILED", f"cannot release mutation lock: {exc}"
                ) from exc
        finally:
            self.acquired = False
            self._close_descriptors()

    def __enter__(self) -> "MutationLock":
        self.acquire()
        return self

    def __exit__(self, _exc_type: Any, _exc: Any, _traceback: Any) -> None:
        self.release()


def _runtime_component(value: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or value in {".", ".."}
        or "/" in value
        or "\\" in value
        or "\x00" in value
    ):
        raise TransactionRecoveryError(
            "CORRUPT_RUNTIME_STATE", f"invalid runtime path component: {value!r}"
        )
    return value


def _open_runtime_directory_at(
    parent_fd: int,
    name: str,
    *,
    create: bool,
    mode: int = 0o700,
) -> int:
    """Open one runtime directory relative to a pinned parent, never following aliases."""

    component = _runtime_component(name)
    if create:
        try:
            os.mkdir(component, mode=mode, dir_fd=parent_fd)
            fsync_directory_fd(parent_fd)
        except FileExistsError:
            pass
    flags = (
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    descriptor = os.open(component, flags, dir_fd=parent_fd)
    metadata = os.fstat(descriptor)
    if not stat.S_ISDIR(metadata.st_mode):
        os.close(descriptor)
        raise TransactionRecoveryError(
            "CORRUPT_RUNTIME_STATE", f"runtime entry is not a directory: {component}"
        )
    return descriptor


def _runtime_entry_metadata(directory_fd: int, name: str) -> os.stat_result | None:
    component = _runtime_component(name)
    try:
        return os.stat(component, dir_fd=directory_fd, follow_symlinks=False)
    except FileNotFoundError:
        return None


def _bounded_runtime_names(directory_fd: int, *, limit: int, label: str) -> list[str]:
    """Enumerate a runtime directory without materializing unbounded attacker state."""

    names: list[str] = []
    try:
        with os.scandir(directory_fd) as entries:
            for entry in entries:
                names.append(_runtime_component(entry.name))
                if len(names) > limit:
                    raise TransactionRecoveryError(
                        "CORRUPT_RUNTIME_STATE",
                        f"{label} exceeds the {limit}-entry safety limit",
                    )
    except TransactionError:
        raise
    except OSError as exc:
        raise TransactionRecoveryError(
            "CORRUPT_RUNTIME_STATE", f"cannot enumerate {label}: {exc}"
        ) from exc
    return sorted(names)


_RUNTIME_READ_STABILITY_DELAY = 0.02


def _read_runtime_bytes_at(
    directory_fd: int,
    name: str,
    *,
    label: str,
    limit: int,
    error_type: type[TransactionError] = TransactionRecoveryError,
) -> bytes:
    """Read a stable bounded regular runtime file from a pinned directory."""

    component = _runtime_component(name)
    descriptor = -1
    try:
        before = os.stat(component, dir_fd=directory_fd, follow_symlinks=False)
        if not stat.S_ISREG(before.st_mode) or before.st_size > limit:
            raise error_type(
                "CORRUPT_RUNTIME_STATE", f"{label} is not a bounded regular file"
            )
        descriptor = os.open(
            component,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NONBLOCK", 0),
            dir_fd=directory_fd,
        )
        opened = os.fstat(descriptor)
        if (
            not stat.S_ISREG(opened.st_mode)
            or opened.st_dev != before.st_dev
            or opened.st_ino != before.st_ino
            or opened.st_size > limit
        ):
            raise error_type(
                "CORRUPT_RUNTIME_STATE", f"{label} changed before it was read"
            )

        def _read_current() -> tuple[bytes, os.stat_result]:
            os.lseek(descriptor, 0, os.SEEK_SET)
            chunks: list[bytes] = []
            total = 0
            while True:
                block = os.read(descriptor, min(1024 * 1024, limit + 1 - total))
                if not block:
                    break
                chunks.append(block)
                total += len(block)
                if total > limit:
                    raise error_type(
                        "CORRUPT_RUNTIME_STATE", f"{label} exceeds its size limit"
                    )
            return b"".join(chunks), os.fstat(descriptor)

        def _require_stable_identity(observed: os.stat_result) -> None:
            rigid = ("st_dev", "st_ino", "st_size", "st_mode")
            if any(
                getattr(opened, field) != getattr(observed, field) for field in rigid
            ):
                raise error_type(
                    "CORRUPT_RUNTIME_STATE", f"{label} changed while it was read"
                )

        raw, after = _read_current()
        _require_stable_identity(after)
        # File times alone prove nothing: coarse clocks can give a same-size
        # rewrite the old mtime, and a sync client can move the mtime without
        # changing a byte. A second read decides both cases; it is served from
        # the page cache, so only a moved mtime pays for a settling delay.
        if after.st_mtime_ns != opened.st_mtime_ns:
            time.sleep(_RUNTIME_READ_STABILITY_DELAY)
        confirmation, confirmed = _read_current()
        _require_stable_identity(confirmed)
        if confirmation != raw:
            raise error_type(
                "CORRUPT_RUNTIME_STATE", f"{label} changed while it was read"
            )
        return raw
    except TransactionError:
        raise
    except OSError as exc:
        raise error_type(
            "CORRUPT_RUNTIME_STATE", f"cannot read {label}: {exc}"
        ) from exc
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def _read_runtime_json_at(
    directory_fd: int,
    name: str,
    *,
    label: str,
    limit: int = MAX_TRANSACTION_RUNTIME_JSON_BYTES,
) -> Any:
    raw = _read_runtime_bytes_at(
        directory_fd,
        name,
        label=label,
        limit=limit,
    )
    try:
        return _strict_json_loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise TransactionRecoveryError(
            "CORRUPT_RUNTIME_STATE", f"cannot parse {label}: {exc}"
        ) from exc


def _atomic_runtime_write_at(
    directory_fd: int,
    name: str,
    data: bytes,
    *,
    mode: int = 0o600,
) -> None:
    """Atomically replace one runtime file inside a pinned directory."""

    component = _runtime_component(name)
    temporary = f".{component}.txn-{os.getpid()}-{uuid.uuid4().hex}"
    descriptor = -1
    try:
        descriptor = os.open(
            temporary,
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | os.O_NOFOLLOW
            | getattr(os, "O_CLOEXEC", 0),
            mode,
            dir_fd=directory_fd,
        )
        with os.fdopen(descriptor, "wb") as handle:
            descriptor = -1
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
            os.fchmod(handle.fileno(), mode)
        os.rename(
            temporary,
            component,
            src_dir_fd=directory_fd,
            dst_dir_fd=directory_fd,
        )
        fsync_directory_fd(directory_fd)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            os.unlink(temporary, dir_fd=directory_fd)
        except FileNotFoundError:
            pass


def _atomic_runtime_json_at(
    directory_fd: int,
    name: str,
    value: Any,
    *,
    error_type: type[TransactionError] = TransactionRecoveryError,
) -> None:
    data = _json_bytes(value)
    if len(data) > MAX_TRANSACTION_RUNTIME_JSON_BYTES:
        raise error_type(
            "RUNTIME_STATE_TOO_LARGE",
            f"runtime JSON exceeds the {MAX_TRANSACTION_RUNTIME_JSON_BYTES}-byte recovery limit",
        )
    try:
        _atomic_runtime_write_at(directory_fd, name, data)
    except OSError as exc:
        raise error_type(
            "CORRUPT_RUNTIME_STATE", f"cannot write confined runtime file {name}: {exc}"
        ) from exc


def _remove_pinned_runtime_tree_at(
    parent_fd: int,
    name: str,
    directory_fd: int,
    *,
    remaining: list[int] | None = None,
    depth: int = 0,
    close_before_rmdir: Callable[[], None] | None = None,
) -> None:
    """Recursively remove only a pinned runtime tree, never a replacement alias."""

    component = _runtime_component(name)
    if depth > MAX_TRANSACTION_RUNTIME_TREE_DEPTH:
        raise TransactionRecoveryError(
            "CORRUPT_RUNTIME_STATE", "transaction runtime tree is nested too deeply"
        )
    if remaining is None:
        remaining = [MAX_TRANSACTION_RUNTIME_TREE_ENTRIES]
    scan_fd = _open_runtime_directory_at(parent_fd, component, create=False)
    try:
        pinned = os.fstat(directory_fd)
        scanned = os.fstat(scan_fd)
        if (pinned.st_dev, pinned.st_ino) != (scanned.st_dev, scanned.st_ino):
            raise _LockIdentityChanged(
                f"runtime directory changed before enumeration: {component}"
            )
        child_names = _bounded_runtime_names(
            scan_fd,
            limit=remaining[0],
            label=f"transaction runtime {component}",
        )
    finally:
        os.close(scan_fd)
    remaining[0] -= len(child_names)
    for child_name in child_names:
        metadata = os.stat(child_name, dir_fd=directory_fd, follow_symlinks=False)
        if stat.S_ISDIR(metadata.st_mode):
            if depth >= MAX_TRANSACTION_RUNTIME_TREE_DEPTH:
                raise TransactionRecoveryError(
                    "CORRUPT_RUNTIME_STATE",
                    "transaction runtime contains an unsupported nested directory",
                )
            child_fd = _open_runtime_directory_at(
                directory_fd, child_name, create=False
            )
            child_closed = False

            def _close_child() -> None:
                nonlocal child_closed
                if not child_closed:
                    child_closed = True
                    os.close(child_fd)

            try:
                if not _lock_entry_matches(directory_fd, child_name, child_fd):
                    raise _LockIdentityChanged(
                        f"runtime directory changed before removal: {child_name}"
                    )
                _remove_pinned_runtime_tree_at(
                    directory_fd,
                    child_name,
                    child_fd,
                    remaining=remaining,
                    depth=depth + 1,
                    close_before_rmdir=_close_child,
                )
            finally:
                _close_child()
        else:
            os.unlink(child_name, dir_fd=directory_fd)
    if not _lock_entry_matches(parent_fd, component, directory_fd):
        raise _LockIdentityChanged(
            f"runtime directory changed before removal: {component}"
        )
    # Close handles pointing at the directory before rmdir so Windows-backed
    # mounts (WSL2 9p/DrvFs, SMB, synced folders) do not fail with EBUSY or
    # leave delete-pending phantom directories behind.
    if close_before_rmdir is not None:
        close_before_rmdir()
    os.rmdir(component, dir_fd=parent_fd)
    fsync_directory_fd(parent_fd)


@dataclass
class _OperationStore:
    name: str
    parent_fd: int
    fd: int
    backups_fd: int | None = None

    def open_backups(self, *, create: bool) -> int | None:
        if self.backups_fd is not None:
            return self.backups_fd
        try:
            self.backups_fd = _open_runtime_directory_at(
                self.fd, "backups", create=create
            )
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise TransactionRecoveryError(
                "CORRUPT_RUNTIME_STATE", f"cannot open transaction backups: {exc}"
            ) from exc
        return self.backups_fd

    def exists(self, name: str) -> bool:
        return _runtime_entry_metadata(self.fd, name) is not None

    def read_json(self, name: str, *, label: str) -> Any:
        return _read_runtime_json_at(self.fd, name, label=label)

    def write_json(
        self,
        name: str,
        value: Any,
        *,
        error_type: type[TransactionError] = TransactionRecoveryError,
    ) -> None:
        _atomic_runtime_json_at(self.fd, name, value, error_type=error_type)

    def write_bundle(self, value: Mapping[str, Any]) -> None:
        data = _json_bytes(dict(value))
        if len(data) > MAX_TRANSACTION_BUNDLE_BYTES:
            raise TransactionValidationError(
                "INVALID_BUNDLE",
                f"bundle exceeds the {MAX_TRANSACTION_BUNDLE_BYTES}-byte limit",
            )
        try:
            _atomic_runtime_write_at(self.fd, "bundle.json", data)
        except OSError as exc:
            raise TransactionRecoveryError(
                "CORRUPT_RUNTIME_STATE", f"cannot write confined bundle copy: {exc}"
            ) from exc

    def assert_current(self) -> None:
        if not _lock_entry_matches(self.parent_fd, self.name, self.fd):
            raise TransactionError(
                "RUNTIME_NAMESPACE_CHANGED",
                f"transaction runtime changed while held: {self.name}",
            )
        if self.backups_fd is not None and not _lock_entry_matches(
            self.fd, "backups", self.backups_fd
        ):
            raise TransactionError(
                "RUNTIME_NAMESPACE_CHANGED",
                f"transaction backups changed while held: {self.name}",
            )

    def close(self) -> None:
        if self.backups_fd is not None:
            fd = self.backups_fd
            self.backups_fd = None
            os.close(fd)
        if self.fd >= 0:
            fd = self.fd
            self.fd = -1
            os.close(fd)

    def __enter__(self) -> "_OperationStore":
        return self

    def __exit__(self, _exc_type: Any, _exc: Any, _traceback: Any) -> None:
        self.close()


@dataclass
class _RuntimeStore:
    root_fd: int
    meta_fd: int
    transactions_fd: int | None

    @classmethod
    def from_lock(cls, lock: MutationLock, *, create: bool) -> "_RuntimeStore":
        root_fd = lock.duplicate_root_fd()
        meta_fd = lock.duplicate_parent_fd()
        transactions_fd: int | None = None
        try:
            try:
                transactions_fd = _open_runtime_directory_at(
                    meta_fd, "transactions", create=create
                )
            except FileNotFoundError:
                if create:
                    raise
            except OSError as exc:
                raise TransactionRecoveryError(
                    "CORRUPT_RUNTIME_STATE", f"cannot open transactions runtime: {exc}"
                ) from exc
            return cls(root_fd, meta_fd, transactions_fd)
        except BaseException:
            if transactions_fd is not None:
                os.close(transactions_fd)
            os.close(meta_fd)
            os.close(root_fd)
            raise

    def operation_names(self) -> list[str]:
        if self.transactions_fd is None:
            return []
        return _bounded_runtime_names(
            self.transactions_fd,
            limit=MAX_TRANSACTION_RUNTIME_ENTRIES,
            label="transactions runtime",
        )

    def read_active_state(self) -> dict[str, Any] | None:
        if _runtime_entry_metadata(self.meta_fd, ACTIVE_STATE_NAME) is None:
            return None
        try:
            doc = _read_runtime_json_at(
                self.meta_fd,
                ACTIVE_STATE_NAME,
                label="active transactions state",
                limit=256 * 1024,
            )
        except TransactionRecoveryError:
            return None
        if (
            not isinstance(doc, dict)
            or doc.get("schema") != ACTIVE_STATE_SCHEMA
            or not isinstance(doc.get("active"), list)
        ):
            return None
        validated: list[str] = []
        for item in doc["active"]:
            if not isinstance(item, str):
                return None
            try:
                validated.append(safe_operation_id(item))
            except TransactionValidationError:
                return None
        return {**doc, "active": validated}

    def write_active_state(self, active: list[str]) -> None:
        deduped = sorted(set(active))
        payload = {
            "schema": ACTIVE_STATE_SCHEMA,
            "active": deduped,
        }
        _atomic_runtime_json_at(self.meta_fd, ACTIVE_STATE_NAME, payload)

    def mark_active(self, operation_id: str) -> None:
        state = self.read_active_state()
        current = list(state["active"]) if state is not None else []
        if operation_id not in current:
            current.append(operation_id)
        self.write_active_state(current)

    def clear_active(self, operation_id: str) -> None:
        state = self.read_active_state()
        if state is None:
            self.write_active_state([])
            return
        remaining = [item for item in state["active"] if item != operation_id]
        self.write_active_state(remaining)

    def assert_current(self) -> None:
        if self.transactions_fd is not None and not _lock_entry_matches(
            self.meta_fd, "transactions", self.transactions_fd
        ):
            raise TransactionError(
                "RUNTIME_NAMESPACE_CHANGED",
                "transactions runtime changed while the mutation lock was held",
            )

    def open_operation(self, name: str, *, create: bool) -> _OperationStore | None:
        operation_id = safe_operation_id(name)
        if self.transactions_fd is None:
            if not create:
                return None
            raise TransactionRecoveryError(
                "CORRUPT_RUNTIME_STATE", "transactions runtime is unavailable"
            )
        try:
            descriptor = _open_runtime_directory_at(
                self.transactions_fd, operation_id, create=create
            )
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise TransactionRecoveryError(
                "CORRUPT_RUNTIME_STATE",
                f"cannot open transaction {operation_id}: {exc}",
            ) from exc
        return _OperationStore(operation_id, self.transactions_fd, descriptor)

    def remove_operation(self, operation: _OperationStore) -> None:
        if self.transactions_fd is None:
            raise TransactionRecoveryError(
                "CORRUPT_RUNTIME_STATE", "transactions runtime is unavailable"
            )
        try:
            if operation.backups_fd is not None:
                if not _lock_entry_matches(operation.fd, "backups", operation.backups_fd):
                    raise _LockIdentityChanged(
                        f"runtime backups changed before removal: {operation.name}"
                    )
                backups_fd = operation.backups_fd
                operation.backups_fd = None
                os.close(backups_fd)
            _remove_pinned_runtime_tree_at(
                self.transactions_fd,
                operation.name,
                operation.fd,
                close_before_rmdir=operation.close,
            )
        except (OSError, _LockIdentityChanged) as exc:
            raise TransactionRecoveryError(
                "CORRUPT_RUNTIME_STATE",
                f"cannot remove transaction {operation.name}: {exc}",
            ) from exc

    def close(self) -> None:
        if self.transactions_fd is not None:
            os.close(self.transactions_fd)
            self.transactions_fd = None
        os.close(self.meta_fd)
        os.close(self.root_fd)

    def __enter__(self) -> "_RuntimeStore":
        return self

    def __exit__(self, _exc_type: Any, _exc: Any, _traceback: Any) -> None:
        self.close()


@dataclass(frozen=True)
class PreparedWrite:
    relative_path: str
    target: Path
    mode: str
    content: bytes
    content_sha256: str
    original_sha256: str | None
    original_mode: int | None
    new_mode: int
    backup_path: Path


@dataclass(frozen=True)
class RecoveryWrite:
    relative_path: str
    original_sha256: str | None
    new_sha256: str
    original_mode: int | None
    new_mode: int
    backup_content: bytes | None


def _load_bundle(
    bundle_or_path: Mapping[str, Any] | Path | str,
) -> tuple[dict[str, Any], Path]:
    if isinstance(bundle_or_path, Mapping):
        try:
            encoded = _json_bytes(dict(bundle_or_path))
            snapshot = _strict_json_loads(encoded.decode("utf-8"))
        except (TypeError, ValueError, RuntimeError) as exc:
            raise TransactionValidationError(
                "INVALID_BUNDLE", f"cannot serialize bundle: {exc}"
            ) from exc
        if not isinstance(snapshot, dict):
            raise TransactionValidationError(
                "INVALID_BUNDLE", "bundle root must be a JSON object"
            )
        bundle = snapshot
        encoded_size = len(encoded)
        if encoded_size > MAX_TRANSACTION_BUNDLE_BYTES:
            raise TransactionValidationError(
                "INVALID_BUNDLE",
                f"bundle exceeds the {MAX_TRANSACTION_BUNDLE_BYTES}-byte limit",
            )
        return bundle, Path.cwd()
    path = Path(bundle_or_path).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    descriptor = -1
    try:
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode):
            raise ValueError("bundle path must be a no-follow regular file")
        if before.st_size > MAX_TRANSACTION_BUNDLE_BYTES:
            raise ValueError(
                f"bundle exceeds the {MAX_TRANSACTION_BUNDLE_BYTES}-byte limit"
            )
        descriptor = os.open(path, read_open_flags())
        opened = os.fstat(descriptor)
        if (
            not stat.S_ISREG(opened.st_mode)
            or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)
            or opened.st_size > MAX_TRANSACTION_BUNDLE_BYTES
        ):
            raise ValueError("bundle file changed before it could be read")
        chunks: list[bytes] = []
        total = 0
        while True:
            block = os.read(
                descriptor,
                min(1024 * 1024, MAX_TRANSACTION_BUNDLE_BYTES + 1 - total),
            )
            if not block:
                break
            chunks.append(block)
            total += len(block)
            if total > MAX_TRANSACTION_BUNDLE_BYTES:
                raise ValueError(
                    f"bundle exceeds the {MAX_TRANSACTION_BUNDLE_BYTES}-byte limit"
                )
        after = os.fstat(descriptor)
        stable = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_mode")
        if any(getattr(opened, field) != getattr(after, field) for field in stable):
            raise ValueError("bundle file changed while it was read")
        bundle = _strict_json_loads(b"".join(chunks).decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise TransactionValidationError(
            "INVALID_BUNDLE", f"cannot read bundle: {exc}"
        ) from exc
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    if not isinstance(bundle, dict):
        raise TransactionValidationError(
            "INVALID_BUNDLE", "bundle root must be an object"
        )
    try:
        canonical_size = len(_json_bytes(bundle))
    except (RecursionError, ValueError) as exc:
        raise TransactionValidationError(
            "INVALID_BUNDLE", "bundle nesting exceeds the supported depth"
        ) from exc
    if canonical_size > MAX_TRANSACTION_BUNDLE_BYTES:
        raise TransactionValidationError(
            "INVALID_BUNDLE",
            "bundle exceeds the canonical serialized-size limit",
        )
    try:
        bundle_dir = path.parent.resolve(strict=True)
    except OSError as exc:
        raise TransactionValidationError(
            "INVALID_BUNDLE", f"cannot resolve bundle directory: {exc}"
        ) from exc
    return bundle, bundle_dir


def _validate_declared_sha256_format(
    raw: Mapping[str, Any], relative: str
) -> str | None:
    declared_hash = raw.get("sha256")
    if "content_file" in raw and declared_hash is None:
        raise TransactionValidationError(
            "CONTENT_HASH_REQUIRED",
            f"content_file writes require a declared SHA-256: {relative}",
        )
    if declared_hash is not None and (
        not isinstance(declared_hash, str)
        or len(declared_hash) != 64
        or declared_hash != declared_hash.lower()
        or any(character not in "0123456789abcdef" for character in declared_hash)
    ):
        raise TransactionValidationError(
            "INVALID_CONTENT_HASH",
            f"declared hash must be lowercase SHA-256: {relative}",
        )
    return declared_hash


def _raw_write_bytes(raw: Mapping[str, Any], bundle_dir: Path) -> bytes:
    has_inline = "content" in raw
    has_file = "content_file" in raw
    if has_inline == has_file:
        raise TransactionValidationError(
            "INVALID_WRITE_CONTENT",
            "write must contain exactly one of content or content_file",
        )
    if has_inline:
        value = raw["content"]
        if not isinstance(value, str):
            raise TransactionValidationError(
                "INVALID_WRITE_CONTENT", "inline write content must be a string"
            )
        content = value.encode("utf-8")
        if len(content) > MAX_TRANSACTION_FILE_BYTES:
            raise TransactionValidationError(
                "TRANSACTION_FILE_TOO_LARGE",
                f"inline write exceeds {MAX_TRANSACTION_FILE_BYTES} bytes",
            )
        return content
    supplied = raw["content_file"]
    if not isinstance(supplied, str) or not supplied or "\x00" in supplied:
        raise TransactionValidationError(
            "INVALID_WRITE_CONTENT", "content_file must be a non-empty path string"
        )
    source = Path(supplied)
    if not source.is_absolute():
        if ".." in source.parts:
            raise TransactionValidationError(
                "CONTENT_FILE_TRAVERSAL",
                f"relative content_file may not traverse parent directories: {supplied}",
            )
        base_dir = canonical(bundle_dir)
        cursor = base_dir
        for part in source.parts[:-1]:
            if part in {"", "."}:
                continue
            cursor = cursor / part
            try:
                parent_meta = cursor.lstat()
            except OSError as exc:
                raise TransactionValidationError(
                    "CONTENT_FILE_MISSING",
                    f"cannot inspect content file parent {cursor}: {exc}",
                ) from exc
            if stat.S_ISLNK(parent_meta.st_mode) or is_name_surrogate(parent_meta):
                raise TransactionValidationError(
                    "CONTENT_FILE_SYMLINK",
                    f"content file parent may not be a symlink: {cursor}",
                )
        source = base_dir / source
        relative_base_dir: Path | None = base_dir
    elif ".." in source.parts:
        raise TransactionValidationError(
            "CONTENT_FILE_TRAVERSAL",
            f"content_file may not contain parent traversal segments: {supplied}",
        )
    else:
        relative_base_dir = None
    try:
        metadata = source.lstat()
    except OSError as exc:
        raise TransactionValidationError(
            "CONTENT_FILE_MISSING", f"cannot inspect content file {source}: {exc}"
        ) from exc
    if stat.S_ISLNK(metadata.st_mode) or is_name_surrogate(metadata):
        raise TransactionValidationError(
            "CONTENT_FILE_SYMLINK", f"content file may not be a symlink: {source}"
        )
    if relative_base_dir is not None and not source.resolve(strict=False).is_relative_to(
        relative_base_dir
    ):
        raise TransactionValidationError(
            "CONTENT_FILE_TRAVERSAL",
            f"relative content_file escapes bundle directory: {supplied}",
        )
    if not stat.S_ISREG(metadata.st_mode):
        raise TransactionValidationError(
            "CONTENT_FILE_NOT_REGULAR", f"content file must be regular: {source}"
        )
    if metadata.st_size > MAX_TRANSACTION_FILE_BYTES:
        raise TransactionValidationError(
            "TRANSACTION_FILE_TOO_LARGE",
            f"content file exceeds {MAX_TRANSACTION_FILE_BYTES} bytes: {source}",
        )
    flags = read_open_flags()
    descriptor = -1
    try:
        descriptor = os.open(source, flags)
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or (before.st_dev, before.st_ino) != (metadata.st_dev, metadata.st_ino)
            or before.st_size > MAX_TRANSACTION_FILE_BYTES
        ):
            raise TransactionValidationError(
                "CONTENT_FILE_CHANGED", f"content file changed before read: {source}"
            )
        chunks: list[bytes] = []
        total = 0
        while True:
            block = os.read(
                descriptor,
                min(1024 * 1024, MAX_TRANSACTION_FILE_BYTES + 1 - total),
            )
            if not block:
                break
            chunks.append(block)
            total += len(block)
            if total > MAX_TRANSACTION_FILE_BYTES:
                raise TransactionValidationError(
                    "TRANSACTION_FILE_TOO_LARGE",
                    f"content file exceeds {MAX_TRANSACTION_FILE_BYTES} bytes: {source}",
                )
        after = os.fstat(descriptor)
        stable_fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_mode")
        if any(
            getattr(before, field) != getattr(after, field) for field in stable_fields
        ):
            raise TransactionValidationError(
                "CONTENT_FILE_CHANGED", f"content file changed during read: {source}"
            )
        return b"".join(chunks)
    except OSError as exc:
        raise TransactionValidationError(
            "CONTENT_FILE_MISSING", f"cannot read content file {source}: {exc}"
        ) from exc
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def _inject_address(markdown: str, address: str, relative_path: str) -> str:
    lines = markdown.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        raise TransactionValidationError(
            "ADDRESS_FRONTMATTER_REQUIRED",
            f"addressed page has no YAML frontmatter: {relative_path}",
        )
    closing_index = next(
        (
            index
            for index, line in enumerate(lines[1:], start=1)
            if line.strip() == "---"
        ),
        None,
    )
    if closing_index is None:
        raise TransactionValidationError(
            "ADDRESS_FRONTMATTER_UNTERMINATED",
            f"addressed page has unterminated YAML frontmatter: {relative_path}",
        )
    declared = [
        line.split(":", 1)[1].strip()
        for line in lines[1:closing_index]
        if line.startswith("address:")
    ]
    if len(declared) > 1:
        raise TransactionValidationError(
            "DUPLICATE_ADDRESS",
            f"addressed page declares address more than once: {relative_path}",
        )
    if declared:
        existing = declared[0]
        if existing != address:
            raise TransactionConflict(
                "ADDRESS_MISMATCH",
                f"{relative_path} already declares {existing}, expected {address}",
            )
        return markdown
    newline = "\r\n" if lines[0].endswith("\r\n") else "\n"
    lines.insert(1, f"address: {address}{newline}")
    return "".join(lines)


_CANONICAL_ADDRESS = re.compile(r"^[cl]-[0-9]{6}$")


def _validate_address_map(vault_root: Path, addresses: Mapping[Any, Any]) -> set[str]:
    """Reject corrupt address ledgers before they can influence page content."""

    seen: dict[str, str] = {}
    for relative, address in addresses.items():
        if not isinstance(relative, str):
            raise TransactionValidationError(
                "INVALID_ADDRESS_MAP", "address map keys must be strings"
            )
        try:
            normalized = _normalize_vault_path(relative)
        except TransactionValidationError as exc:
            raise TransactionValidationError(
                "INVALID_ADDRESS_MAP", f"unsafe address map page {relative!r}: {exc}"
            ) from exc
        parsed = PurePosixPath(normalized)
        if (
            not parsed.parts
            or parsed.parts[0] != "wiki"
            or parsed.suffix.lower() != ".md"
        ):
            raise TransactionValidationError(
                "INVALID_ADDRESS_MAP",
                f"address map keys must be canonical wiki Markdown paths: {relative!r}",
            )
        if (
            not isinstance(address, str)
            or _CANONICAL_ADDRESS.fullmatch(address) is None
            or int(address[2:]) < 1
        ):
            raise TransactionValidationError(
                "INVALID_ADDRESS_MAP",
                f"address map value for {relative} must match c-000001 or l-000001",
            )
        prior = seen.get(address)
        if prior is not None:
            raise TransactionValidationError(
                "INVALID_ADDRESS_MAP",
                f"address {address} is assigned to both {prior} and {relative}",
            )
        seen[address] = relative
    return set(seen)


def _expand_managed_metadata(
    vault_root: Path,
    bundle: dict[str, Any],
    bundle_dir: Path,
    *,
    root_fd: int | None = None,
    meta_fd: int | None = None,
) -> dict[str, Any]:
    """Expand address/source requests into ordinary transaction writes.

    Expansion happens while the vault-wide mutation lock is held, so counter,
    page frontmatter, address map, and source records share one journal.
    """

    address_requests = bundle.get("address_requests", [])
    source_updates = bundle.get("source_manifest_updates", {})
    if not isinstance(address_requests, list):
        raise TransactionValidationError(
            "INVALID_ADDRESS_REQUESTS", "address_requests must be an array"
        )
    if not isinstance(source_updates, dict):
        raise TransactionValidationError(
            "INVALID_SOURCE_UPDATES", "source_manifest_updates must be an object"
        )
    operation_type = bundle.get("operation_type")
    raw_writes = bundle.get("writes")
    if not isinstance(raw_writes, list):
        raise TransactionValidationError("NO_WRITES", "bundle writes must be an array")
    managed_by_key = {
        _portable_name_key(path): path for path in _MANAGED_METADATA_PATHS
    }
    direct_managed: set[str] = set()
    for raw in raw_writes:
        if not isinstance(raw, dict) or not isinstance(raw.get("path"), str):
            continue
        supplied = raw["path"]
        canonical_managed = managed_by_key.get(_portable_name_key(supplied))
        if canonical_managed is not None:
            if supplied != canonical_managed:
                raise TransactionValidationError(
                    "CASEFOLD_PATH_ALIAS",
                    f"managed metadata path must use canonical case: {supplied}",
                )
            direct_managed.add(supplied)
    unauthorized_managed = {
        path
        for path in direct_managed
        if operation_type not in _DIRECT_MANAGED_METADATA_AUTHORITY[path]
    }
    if unauthorized_managed:
        raise TransactionValidationError(
            "MANAGED_METADATA_COLLISION",
            "managed metadata is request-owned for this operation type: "
            + ", ".join(sorted(unauthorized_managed)),
        )
    if (
        address_requests or source_updates
    ) and operation_type not in _MANAGED_REQUEST_OPERATIONS:
        raise TransactionValidationError(
            "MANAGED_REQUEST_SCOPE_VIOLATION",
            "only ingest and autoresearch operations may submit managed metadata requests",
        )
    if not address_requests and not source_updates:
        return bundle

    expanded_value = json.loads(json.dumps(bundle))
    if not isinstance(expanded_value, dict):  # defensive type narrowing
        raise TransactionValidationError(
            "INVALID_BUNDLE", "bundle root must be an object"
        )
    expanded: dict[str, Any] = expanded_value
    writes = expanded.get("writes")
    if not isinstance(writes, list):
        raise TransactionValidationError("NO_WRITES", "bundle writes must be an array")
    by_path: dict[str, dict[str, Any]] = {}
    for raw in writes:
        if isinstance(raw, dict) and isinstance(raw.get("path"), str):
            by_path[raw["path"]] = raw
    collision = {
        path
        for path in by_path
        if _portable_name_key(path)
        in {_portable_name_key(managed) for managed in _MANAGED_METADATA_PATHS}
    }
    if collision:
        raise TransactionValidationError(
            "MANAGED_METADATA_COLLISION",
            "managed metadata must be expressed through address/source requests: "
            + ", ".join(sorted(collision)),
        )

    manifest_bytes = read_vault_regular(
        vault_root,
        ".raw/.manifest.json",
        limit=16 * 1024 * 1024,
        root_fd=root_fd,
        meta_fd=meta_fd,
    )
    if manifest_bytes is not None:
        try:
            manifest = _strict_json_loads(manifest_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            raise TransactionValidationError(
                "INVALID_SOURCE_MANIFEST",
                f"cannot read existing source manifest: {exc}",
            ) from exc
        if not isinstance(manifest, dict):
            raise TransactionValidationError(
                "INVALID_SOURCE_MANIFEST", "source manifest root must be an object"
            )
        manifest_mode = "replace"
    else:
        manifest = {"version": 1, "sources": {}, "address_map": {}}
        manifest_mode = "create"
    sources = manifest.setdefault("sources", {})
    addresses = manifest.setdefault("address_map", {})
    if not isinstance(sources, dict) or not isinstance(addresses, dict):
        raise TransactionValidationError(
            "INVALID_SOURCE_MANIFEST", "sources and address_map must be objects"
        )
    used_addresses = _validate_address_map(vault_root, addresses)
    for source_id, record in source_updates.items():
        if (
            not isinstance(source_id, str)
            or not source_id
            or not isinstance(record, dict)
        ):
            raise TransactionValidationError(
                "INVALID_SOURCE_UPDATE",
                "source updates require non-empty string keys and objects",
            )
        sources[source_id] = record

    if address_requests:
        counter_bytes = read_vault_regular(
            vault_root,
            ".vault-meta/address-counter.txt",
            limit=64 * 1024,
            root_fd=root_fd,
            meta_fd=meta_fd,
        )
        if counter_bytes is not None:
            try:
                counter_text = counter_bytes.decode("utf-8").strip()
            except UnicodeDecodeError as exc:
                raise TransactionValidationError(
                    "INVALID_ADDRESS_COUNTER", f"cannot read address counter: {exc}"
                ) from exc
            if not counter_text.isascii() or not counter_text.isdigit():
                raise TransactionValidationError(
                    "INVALID_ADDRESS_COUNTER",
                    "address counter must contain decimal digits",
                )
            next_address = int(counter_text)
            counter_mode = "replace"
        else:
            next_address = 1
            counter_mode = "create"
        if next_address < 1:
            raise TransactionValidationError(
                "INVALID_ADDRESS_COUNTER", "address counter must be a positive integer"
            )
        if next_address > 999999:
            raise TransactionValidationError(
                "ADDRESS_SPACE_EXHAUSTED", "six-digit address space is exhausted"
            )
        seen_requests: set[str] = set()
        for request in address_requests:
            if not isinstance(request, dict):
                raise TransactionValidationError(
                    "INVALID_ADDRESS_REQUEST", "each address request must be an object"
                )
            relative = request.get("path")
            prefix = request.get("prefix", "c")
            if not isinstance(relative, str) or relative not in by_path:
                raise TransactionValidationError(
                    "INVALID_ADDRESS_REQUEST",
                    "address request path must name a bundle write",
                )
            parsed_rel = PurePosixPath(relative)
            if (
                len(parsed_rel.parts) < 2
                or parsed_rel.parts[0] != "wiki"
                or parsed_rel.suffix.lower() != ".md"
            ):
                raise TransactionValidationError(
                    "INVALID_ADDRESS_REQUEST",
                    f"address request must target a canonical wiki Markdown page: {relative}",
                )
            if relative in seen_requests:
                raise TransactionValidationError(
                    "DUPLICATE_ADDRESS_REQUEST",
                    f"duplicate address request: {relative}",
                )
            seen_requests.add(relative)
            if prefix not in {"c", "l"}:
                raise TransactionValidationError(
                    "INVALID_ADDRESS_PREFIX", f"unsupported address prefix: {prefix!r}"
                )
            address = addresses.get(relative)
            if address is None:
                if next_address > 999999:
                    raise TransactionValidationError(
                        "ADDRESS_SPACE_EXHAUSTED",
                        "six-digit address space is exhausted",
                    )
                address = f"{prefix}-{next_address:06d}"
                if address in used_addresses:
                    raise TransactionValidationError(
                        "ADDRESS_COUNTER_COLLISION",
                        f"address counter would reassign existing address {address}",
                    )
                next_address += 1
                addresses[relative] = address
                used_addresses.add(address)
            elif not isinstance(address, str):
                raise TransactionValidationError(
                    "INVALID_ADDRESS_MAP",
                    f"address map value for {relative} must be a string",
                )
            elif not address.startswith(f"{prefix}-"):
                raise TransactionValidationError(
                    "ADDRESS_PREFIX_MISMATCH",
                    f"{relative} is mapped to {address}, not requested prefix {prefix}",
                )
            raw = by_path[relative]
            declared_hash = _validate_declared_sha256_format(raw, relative)
            raw_bytes = _raw_write_bytes(raw, bundle_dir)
            if declared_hash is not None and declared_hash != sha256_bytes(raw_bytes):
                raise TransactionValidationError(
                    "CONTENT_HASH_MISMATCH",
                    f"declared hash does not match content for {relative}",
                )
            try:
                markdown = raw_bytes.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise TransactionValidationError(
                    "ADDRESS_CONTENT_NOT_TEXT",
                    f"addressed page is not UTF-8 Markdown: {relative}",
                ) from exc
            raw.pop("content_file", None)
            raw["content"] = _inject_address(markdown, address, relative)
            raw.pop("sha256", None)
        _validate_address_map(vault_root, addresses)
        writes.append(
            {
                "path": ".vault-meta/address-counter.txt",
                "mode": counter_mode,
                "content": f"{next_address}\n",
            }
        )
        expanded.setdefault("expected_hashes", {})[
            ".vault-meta/address-counter.txt"
        ] = _safe_hash(
            vault_root,
            ".vault-meta/address-counter.txt",
            root_fd=root_fd,
            meta_fd=meta_fd,
        )

    writes.append(
        {
            "path": ".raw/.manifest.json",
            "mode": manifest_mode,
            "content": _json_bytes(manifest).decode("utf-8"),
        }
    )
    expanded.setdefault("expected_hashes", {})[".raw/.manifest.json"] = _safe_hash(
        vault_root, ".raw/.manifest.json", root_fd=root_fd, meta_fd=meta_fd
    )
    return expanded


def _validate_markdown(data: bytes, relative_path: str) -> None:
    if not relative_path.lower().endswith(".md"):
        return
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise TransactionValidationError(
            "INVALID_MARKDOWN", f"{relative_path} is not UTF-8"
        ) from exc
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if not normalized.startswith("---\n"):
        return
    rest = normalized[4:]
    # Accept empty frontmatter (---\n---), EOF-terminated closer, and YAML `...`.
    for line in rest.split("\n"):
        if line in {"---", "..."}:
            return
    raise TransactionValidationError(
        "INVALID_MARKDOWN", f"{relative_path} has unterminated frontmatter"
    )


def _validate_json(data: bytes, relative_path: str) -> None:
    if not relative_path.lower().endswith(".json"):
        return
    try:
        _strict_json_loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise TransactionValidationError(
            "INVALID_JSON", f"{relative_path} is not valid JSON: {exc}"
        ) from exc


def _validate_native_artifact(
    vault_root: Path,
    data: bytes,
    relative: str,
    *,
    root_fd: int | None,
    meta_fd: int | None,
    planned_paths: frozenset[str] = frozenset(),
) -> None:
    if not relative.lower().endswith((".canvas", ".base")):
        return
    from .artifacts import ArtifactValidationError, validate_base_bytes, validate_canvas_bytes

    def reference_exists(reference: str) -> bool:
        normalized, path = _safe_vault_path(vault_root, reference)
        if normalized in planned_paths:
            return True
        descriptor = -1
        parent_descriptor = -1
        reference_flags = read_open_flags() | getattr(os, "O_NONBLOCK", 0)
        try:
            if root_fd is not None or _supports_confined_dirfd():
                parent_descriptor, leaf = _open_parent_directory(
                    vault_root, normalized, create=False, root_fd=root_fd, meta_fd=meta_fd,
                )
                descriptor = os.open(leaf, reference_flags, dir_fd=parent_descriptor)
            else:
                descriptor = os.open(path, reference_flags)
            metadata = os.fstat(descriptor)
            return stat.S_ISREG(metadata.st_mode) and not is_name_surrogate(metadata)
        except FileNotFoundError:
            return False
        finally:
            if descriptor >= 0:
                os.close(descriptor)
            if parent_descriptor >= 0:
                os.close(parent_descriptor)

    try:
        if relative.lower().endswith(".canvas"):
            validate_canvas_bytes(data, reference_exists=reference_exists)
        else:
            validate_base_bytes(data)
    except (ArtifactValidationError, TransactionValidationError, OSError) as exc:
        code = "INVALID_CANVAS" if relative.lower().endswith(".canvas") else "INVALID_BASE"
        raise TransactionValidationError(code, f"{relative}: {exc}") from exc


def _is_reserved_write_path(relative: str) -> bool:
    relative = _portable_name_key(relative)
    if any(
        relative == _portable_name_key(reserved)
        or relative.startswith(_portable_name_key(reserved) + "/")
        for reserved in _RESERVED_WRITE_PATHS
    ):
        return True
    return any(
        relative == _portable_name_key(prefix)
        or relative.startswith(_portable_name_key(prefix) + ".")
        or relative.startswith(_portable_name_key(prefix) + "/")
        for prefix in _RESERVED_WRITE_PREFIXES
    )


def _validate_operation_write_scope(
    operation_type: str,
    relative: str,
    *,
    write_mode: Any,
    journal_replay: bool = False,
) -> None:
    """Enforce the declared workflow's writable content domain."""

    parts = PurePosixPath(relative).parts
    first = parts[0] if parts else ""
    required_case = _POLICY_ROOT_CASE.get(_portable_name_key(first))
    if required_case is not None and first != required_case:
        raise TransactionValidationError(
            "CASEFOLD_PATH_ALIAS",
            f"policy namespace must use canonical case {required_case!r}: {relative}",
        )
    if _is_reserved_write_path(relative):
        raise TransactionValidationError(
            "RESERVED_WRITE_PATH",
            f"product and runtime internals cannot be bundle targets: {relative}",
        )
    managed_by_key = {
        _portable_name_key(path): path for path in _MANAGED_METADATA_PATHS
    }
    managed = managed_by_key.get(_portable_name_key(relative))
    if managed is not None:
        if relative != managed:
            raise TransactionValidationError(
                "CASEFOLD_PATH_ALIAS",
                f"managed metadata path must use canonical case: {relative}",
            )
        if (
            operation_type in _MANAGED_REQUEST_OPERATIONS
            or operation_type in (_DIRECT_MANAGED_METADATA_AUTHORITY[managed])
        ):
            return
        raise TransactionValidationError(
            "WRITE_SCOPE_VIOLATION",
            f"{operation_type} operations may not write managed metadata: {relative}",
        )
    if operation_type in {"setup", "migration"}:
        allowed = _BOOTSTRAP_COMMON_PATHS | (
            _SETUP_EXTENSION_PATHS if operation_type == "setup" else set()
        )
        if relative not in allowed:
            raise TransactionValidationError(
                "WRITE_SCOPE_VIOLATION",
                f"{operation_type} operations may write only declared bootstrap paths: {relative}",
            )
    if operation_type == "configuration" and relative != ".vault-meta/mode.json":
        raise TransactionValidationError(
            "WRITE_SCOPE_VIOLATION",
            f"configuration operations may write only .vault-meta/mode.json: {relative}",
        )
    if operation_type == "base" and not (
        relative.startswith("wiki/") and relative.endswith(".base")
    ):
        raise TransactionValidationError(
            "WRITE_SCOPE_VIOLATION",
            f"base operations may write only wiki .base files: {relative}",
        )
    if operation_type == "canvas" and not (
        (relative.startswith("wiki/canvases/") and relative.endswith(".canvas"))
        or relative == _CANVAS_CATALOG_PATH
        # Journals written before the catalog rename must stay recoverable.
        or (journal_replay and relative == _LEGACY_CANVAS_CATALOG_PATH)
    ):
        raise TransactionValidationError(
            "WRITE_SCOPE_VIOLATION",
            "canvas operations may write only wiki/canvases/*.canvas "
            f"and {_CANVAS_CATALOG_PATH}: {relative}",
        )
    if operation_type == "fold" and not (
        (
            relative.startswith("wiki/folds/")
            and relative.endswith(".md")
            and len(PurePosixPath(relative).parts) == 3
        )
        or relative in {"wiki/index.md", "wiki/log.md"}
    ):
        raise TransactionValidationError(
            "WRITE_SCOPE_VIOLATION",
            f"fold operations may write only one fold page, wiki/index.md, and wiki/log.md: {relative}",
        )
    if operation_type in _WIKI_ONLY_OPERATIONS and not relative.startswith("wiki/"):
        raise TransactionValidationError(
            "WRITE_SCOPE_VIOLATION",
            f"{operation_type} operations may write only wiki content: {relative}",
        )
    if operation_type in _WIKI_AND_RAW_OPERATIONS and not (
        relative.startswith("wiki/") or relative.startswith(".raw/")
    ):
        raise TransactionValidationError(
            "WRITE_SCOPE_VIOLATION",
            f"{operation_type} operations may write only wiki or raw-source content: {relative}",
        )
    if operation_type == "capture":
        parts = PurePosixPath(relative).parts
        if (
            write_mode != "create"
            or len(parts) != 3
            or parts[:2] != (".raw", "captured")
        ):
            raise TransactionValidationError(
                "WRITE_SCOPE_VIOLATION",
                f"capture operations may only create content-addressed captured files: {relative}",
            )


def _validate_operation_bundle_scope(
    operation_type: str,
    prepared: Iterable[PreparedWrite],
) -> None:
    """Validate coupled path sets that cannot be checked one write at a time."""

    if operation_type != "fold":
        return
    paths = {write.relative_path for write in prepared}
    fold_pages = {
        path
        for path in paths
        if path.startswith("wiki/folds/") and path.endswith(".md")
    }
    if len(fold_pages) != 1 or paths != fold_pages | {"wiki/index.md", "wiki/log.md"}:
        raise TransactionValidationError(
            "WRITE_SCOPE_VIOLATION",
            "fold operations require exactly one fold page plus wiki/index.md and wiki/log.md",
        )


def _prepare_writes(
    vault_root: Path,
    bundle: Mapping[str, Any],
    bundle_dir: Path,
    transaction_dir: Path | None,
    *,
    backups_fd: int | None = None,
    root_fd: int | None = None,
    meta_fd: int | None = None,
) -> list[PreparedWrite]:
    raw_writes = bundle.get("writes")
    if not isinstance(raw_writes, list) or not raw_writes:
        raise TransactionValidationError(
            "NO_WRITES", "bundle must contain at least one write"
        )
    if len(raw_writes) > MAX_TRANSACTION_WRITES:
        raise TransactionValidationError(
            "TRANSACTION_WRITE_LIMIT",
            f"bundle exceeds the {MAX_TRANSACTION_WRITES}-write recovery limit",
        )
    # Lexical portability pre-pass before any filesystem probe so unportable
    # plans are rejected with the same code on every platform (a Windows lstat
    # of e.g. "a:b.md" would otherwise fail first with a different error).
    # expected_hashes keys are deliberately exempt: probe-only keys are read
    # preconditions, and a legacy vault must stay able to pin the state of a
    # pre-existing file whose historical name violates the portable rules.
    for raw in raw_writes:
        if isinstance(raw, dict) and isinstance(raw.get("path"), str):
            _assert_portable_write_path(raw["path"])
    expected = bundle.get("expected_hashes")
    if not isinstance(expected, dict):
        raise TransactionValidationError(
            "INVALID_EXPECTED_HASHES", "expected_hashes must be an object"
        )
    if len(expected) > MAX_TRANSACTION_WRITES:
        raise TransactionValidationError(
            "TRANSACTION_WRITE_LIMIT",
            f"expected hashes exceed the {MAX_TRANSACTION_WRITES}-path recovery limit",
        )
    normalized_expected: dict[str, str | None] = {}
    expected_casefold: dict[str, str] = {}
    for raw_path, digest in expected.items():
        normalized_path = (
            _normalize_vault_path(raw_path)
            if root_fd is not None
            else _safe_vault_path(vault_root, raw_path)[0]
        )
        _assert_no_existing_portable_alias(
            vault_root,
            normalized_path,
            root_fd=root_fd,
            meta_fd=meta_fd,
        )
        folded_path = _portable_name_key(normalized_path)
        prior_expected = expected_casefold.get(folded_path)
        if prior_expected is not None and prior_expected != normalized_path:
            raise TransactionValidationError(
                "CASEFOLD_PATH_COLLISION",
                f"expected hashes contain case-colliding paths: {prior_expected}, {normalized_path}",
            )
        expected_casefold[folded_path] = normalized_path
        if digest is not None and (
            not isinstance(digest, str)
            or len(digest) != 64
            or digest != digest.lower()
            or any(
                character not in "0123456789abcdef" for character in digest.casefold()
            )
        ):
            raise TransactionValidationError(
                "INVALID_EXPECTED_HASH",
                f"expected hash for {normalized_path} must be SHA-256 or null",
            )
        normalized_expected[normalized_path] = digest
    _assert_read_preconditions(
        vault_root,
        bundle,
        root_fd=root_fd,
        meta_fd=meta_fd,
    )
    seen: set[str] = set()
    seen_casefold: dict[str, str] = {}
    prepared: list[PreparedWrite] = []
    total_content_bytes = 0
    total_backup_bytes = 0
    if backups_fd is None:
        if transaction_dir is None:
            raise TransactionValidationError(
                "UNSAFE_RUNTIME_PATH", "transaction backup destination is unavailable"
            )
        backup_dir = transaction_dir / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(backup_dir, 0o700)
    else:
        backup_dir = Path("backups")

    for index, raw in enumerate(raw_writes):
        if not isinstance(raw, dict):
            raise TransactionValidationError(
                "INVALID_WRITE", f"write {index} must be an object"
            )
        relative = raw.get("path")
        if root_fd is None:
            normalized, target = _safe_vault_path(vault_root, relative)
        else:
            normalized = _normalize_vault_path(relative)
            target = vault_root.joinpath(*PurePosixPath(normalized).parts)
        _assert_no_existing_portable_alias(
            vault_root,
            normalized,
            root_fd=root_fd,
            meta_fd=meta_fd,
        )
        if normalized in seen:
            raise TransactionValidationError(
                "DUPLICATE_WRITE", f"duplicate write path: {normalized}"
            )
        seen.add(normalized)
        folded_path = _portable_name_key(normalized)
        prior_write = seen_casefold.get(folded_path)
        if prior_write is not None and prior_write != normalized:
            raise TransactionValidationError(
                "CASEFOLD_PATH_COLLISION",
                f"bundle contains case-colliding writes: {prior_write}, {normalized}",
            )
        seen_casefold[folded_path] = normalized
        if normalized not in normalized_expected:
            raise TransactionValidationError(
                "MISSING_EXPECTED_HASH",
                f"every write requires an expected_hashes entry: {normalized}",
            )
        mode = raw.get("mode")
        if not isinstance(mode, str) or mode not in {"create", "replace"}:
            raise TransactionValidationError(
                "INVALID_WRITE_MODE", f"{relative} mode must be create or replace"
            )
        _validate_operation_write_scope(
            str(bundle.get("operation_type")),
            normalized,
            write_mode=mode,
        )
        if (
            _portable_name_key(normalized).startswith(".raw/")
            and _portable_name_key(normalized) != ".raw/.manifest.json"
            and mode != "create"
        ):
            raise TransactionValidationError(
                "RAW_IS_CREATE_ONLY",
                f"raw source payloads cannot be replaced: {relative}",
            )
        declared_hash = _validate_declared_sha256_format(raw, relative)
        content = _raw_write_bytes(raw, bundle_dir)
        if normalized in CANONICAL_LEDGER_PATHS and len(content) > MAX_CANONICAL_LEDGER_BYTES:
            raise TransactionValidationError(
                "LEDGER_CAPACITY_EXCEEDED",
                ledger_capacity_message(normalized, len(content)),
            )
        total_content_bytes += len(content)
        if total_content_bytes > MAX_TRANSACTION_TOTAL_BYTES:
            raise TransactionValidationError(
                "TRANSACTION_TOTAL_TOO_LARGE",
                f"transaction content exceeds {MAX_TRANSACTION_TOTAL_BYTES} bytes",
            )
        content_hash = sha256_bytes(content)
        if declared_hash is not None and declared_hash != content_hash:
            raise TransactionValidationError(
                "CONTENT_HASH_MISMATCH",
                f"declared hash does not match content for {relative}",
            )
        _validate_json(content, normalized)
        _validate_markdown(content, normalized)
        current_hash, original_mode = _safe_file_state(
            vault_root,
            normalized,
            max_bytes=MAX_TRANSACTION_FILE_BYTES,
            root_fd=root_fd,
            meta_fd=meta_fd,
        )
        if normalized_expected[normalized] != current_hash:
            raise TransactionConflict(
                "EXPECTED_HASH_MISMATCH",
                f"{normalized} changed since the operation was drafted",
            )
        if mode == "create" and current_hash is not None:
            raise TransactionConflict(
                "CREATE_TARGET_EXISTS", f"create target exists: {normalized}"
            )
        if mode == "replace" and current_hash is None:
            raise TransactionConflict(
                "REPLACE_TARGET_MISSING", f"replace target is missing: {normalized}"
            )
        backup = backup_dir / f"{index:04d}.original"
        if current_hash is not None:
            original_content = read_vault_regular(
                vault_root,
                normalized,
                limit=MAX_TRANSACTION_FILE_BYTES,
                missing_ok=False,
                root_fd=root_fd,
                meta_fd=meta_fd,
            )
            assert original_content is not None
            if sha256_bytes(original_content) != current_hash:
                raise TransactionConflict(
                    "EXPECTED_HASH_MISMATCH",
                    f"{normalized} changed while the operation was prepared",
                )
            total_backup_bytes += len(original_content)
            if total_backup_bytes > MAX_TRANSACTION_TOTAL_BYTES:
                raise TransactionValidationError(
                    "TRANSACTION_TOTAL_TOO_LARGE",
                    f"transaction backups exceed {MAX_TRANSACTION_TOTAL_BYTES} bytes",
                )
            if backups_fd is None:
                atomic_write(backup, original_content, mode=0o600)
            else:
                _atomic_runtime_write_at(
                    backups_fd, backup.name, original_content, mode=0o600
                )
        prepared.append(
            PreparedWrite(
                relative_path=normalized,
                target=target,
                mode=mode,
                content=content,
                content_sha256=content_hash,
                original_sha256=current_hash,
                original_mode=original_mode,
                new_mode=original_mode if original_mode is not None else 0o600,
                backup_path=backup,
            )
        )
    extra_expected = sorted(set(normalized_expected).difference(seen))
    if extra_expected:
        raise TransactionValidationError(
            "UNUSED_EXPECTED_HASH",
            "expected_hashes contains paths that are not writes: "
            + ", ".join(extra_expected),
        )
    _validate_operation_bundle_scope(str(bundle.get("operation_type")), prepared)
    planned_paths = frozenset(write.relative_path for write in prepared)
    for write in prepared:
        _validate_native_artifact(vault_root, write.content, write.relative_path,
                                  root_fd=root_fd, meta_fd=meta_fd,
                                  planned_paths=planned_paths)
    _validate_provenance_writes(vault_root, prepared, root_fd=root_fd, meta_fd=meta_fd)
    return prepared


def _assert_read_preconditions(
    vault_root: Path,
    bundle: Mapping[str, Any],
    *,
    root_fd: int | None = None,
    meta_fd: int | None = None,
) -> None:
    """Require non-write inputs to retain their reviewed file state."""

    raw = bundle.get("read_preconditions", {})
    if not isinstance(raw, dict):
        raise TransactionValidationError(
            "INVALID_READ_PRECONDITIONS",
            "read_preconditions must be an object",
        )
    # Read preconditions do not create backups or recovery journal entries, so
    # the write-cardinality limit is not their safety envelope. `_load_bundle`
    # already bounds the complete canonical bundle bytes, and path validation
    # bounds every individual key. Reusing the write limit here would reject a
    # previously valid migration solely because it observes many source files.
    normalized: dict[str, str | None] = {}
    casefolded: dict[str, str] = {}
    for raw_path, digest in raw.items():
        path = (
            _normalize_vault_path(raw_path, existing=True)
            if root_fd is not None
            else _safe_vault_path(vault_root, raw_path, existing=True)[0]
        )
        folded = _portable_name_key(path)
        prior = casefolded.get(folded)
        if prior is not None and prior != path:
            raise TransactionValidationError(
                "CASEFOLD_PATH_COLLISION",
                f"read preconditions contain case-colliding paths: {prior}, {path}",
            )
        casefolded[folded] = path
        if digest is not None and (
            not isinstance(digest, str)
            or len(digest) != 64
            or digest != digest.lower()
            or any(character not in "0123456789abcdef" for character in digest)
        ):
            raise TransactionValidationError(
                "INVALID_READ_PRECONDITION",
                f"read precondition for {path} must be SHA-256 or null",
            )
        normalized[path] = digest
    for path, expected in normalized.items():
        try:
            observed = _safe_hash(
                vault_root,
                path,
                root_fd=root_fd,
                meta_fd=meta_fd,
                existing=True,
            )
        except TransactionValidationError:
            raise
        except OSError as exc:
            raise TransactionValidationError(
                "UNSAFE_READ_PRECONDITION",
                f"cannot inspect read precondition {path}: {exc}",
            ) from exc
        if observed != expected:
            raise TransactionConflict(
                "READ_PRECONDITION_MISMATCH",
                f"{path} changed since the operation was drafted",
            )


def _validate_provenance_writes(
    vault_root: Path,
    prepared: Iterable[PreparedWrite],
    *,
    root_fd: int | None = None,
    meta_fd: int | None = None,
) -> None:
    """Validate the complete prospective source/claim ledger pair."""

    from .ledgers import (
        CLAIM_PATH,
        SOURCE_PATH,
        strict_json_loads,
        validate_claim_ledger,
        validate_source_ledger,
    )

    planned = {write.relative_path: write.content for write in prepared}
    if SOURCE_PATH not in planned and CLAIM_PATH not in planned:
        return

    # Distinguishes an absent ledger file from one that parses to JSON null,
    # which exists and must fail the object-root check like any non-object.
    absent = object()

    def document(relative: str) -> Any:
        if relative in planned:
            data = planned[relative]
        else:
            try:
                loaded = read_vault_regular(
                    vault_root,
                    relative,
                    limit=MAX_CANONICAL_LEDGER_BYTES,
                    root_fd=root_fd,
                    meta_fd=meta_fd,
                )
                if loaded is None:
                    return absent
                digest, _ = _safe_file_state(
                    vault_root,
                    relative,
                    max_bytes=MAX_CANONICAL_LEDGER_BYTES,
                    root_fd=root_fd,
                    meta_fd=meta_fd,
                )
            except TransactionValidationError as exc:
                if exc.code not in {"VAULT_FILE_TOO_LARGE", "TRANSACTION_FILE_TOO_LARGE"}:
                    raise
                raise TransactionValidationError(
                    "LEDGER_CAPACITY_EXCEEDED",
                    ledger_capacity_message(relative, f"more than {MAX_CANONICAL_LEDGER_BYTES}") + f" ({exc})",
                ) from exc
            data = loaded
            if sha256_bytes(data) != digest:
                raise TransactionConflict(
                    "EXPECTED_HASH_MISMATCH",
                    f"{relative} changed during ledger validation",
                )
        try:
            return strict_json_loads(data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise TransactionValidationError(
                "INVALID_PROVENANCE_LEDGER", f"{relative} is not valid JSON: {exc}"
            ) from exc

    source = document(SOURCE_PATH)
    claims = document(CLAIM_PATH)
    errors: list[dict[str, str]] = []

    def anchored_hash(relative: str) -> str | None:
        return _safe_hash(vault_root, relative, root_fd=root_fd, meta_fd=meta_fd)

    def anchored_read(relative: str) -> bytes | None:
        return read_vault_regular(
            vault_root,
            relative,
            limit=16 * 1024 * 1024,
            root_fd=root_fd,
            meta_fd=meta_fd,
        )

    if claims is not absent and source is absent:
        errors.append(
            {
                "path": SOURCE_PATH,
                "message": "source ledger is required when a claim ledger exists",
            }
        )
    if source is not absent:
        if not isinstance(source, dict):
            errors.append(
                {"path": SOURCE_PATH, "message": "ledger root must be an object"}
            )
        else:
            try:
                errors.extend(
                    {
                        "path": f"{SOURCE_PATH}:{item['path']}",
                        "message": item["message"],
                    }
                    for item in validate_source_ledger(
                        source,
                        vault_root=vault_root,
                        planned_files={
                            path: sha256_bytes(content)
                            for path, content in planned.items()
                        },
                        hash_reader=anchored_hash,
                    )
                )
            except VaultSelectionError as exc:
                errors.append({"path": SOURCE_PATH, "message": str(exc)})
    if claims is not absent:
        if not isinstance(claims, dict):
            errors.append(
                {"path": CLAIM_PATH, "message": "ledger root must be an object"}
            )
        else:
            source_for_claims = source if isinstance(source, dict) else {"sources": {}}
            errors.extend(
                {"path": f"{CLAIM_PATH}:{item['path']}", "message": item["message"]}
                for item in validate_claim_ledger(
                    claims,
                    source_for_claims,
                    vault_root=vault_root,
                    planned_files=planned,
                    file_reader=anchored_read,
                )
            )
    if errors:
        ordered = sorted(errors, key=lambda item: (item["path"], item["message"]))
        detail = "; ".join(f"{item['path']}: {item['message']}" for item in ordered)
        raise TransactionValidationError("INVALID_PROVENANCE_LEDGER", detail)


def _journal_for(
    operation_id: str,
    operation_type: str,
    writes: Iterable[PreparedWrite],
    *,
    input_bundle_hash: str,
    expanded_bundle_hash: str,
    approval_hash: str,
) -> dict[str, Any]:
    return {
        "schema": JOURNAL_SCHEMA,
        "operation_id": operation_id,
        "operation_type": operation_type,
        "input_bundle_sha256": input_bundle_hash,
        "expanded_bundle_sha256": expanded_bundle_hash,
        "approval_sha256": approval_hash,
        "state": "prepared",
        "created_epoch": time.time(),
        "writes": [
            {
                "path": write.relative_path,
                "mode": write.mode,
                "new_sha256": write.content_sha256,
                "original_sha256": write.original_sha256,
                "original_mode": write.original_mode,
                "new_mode": write.new_mode,
                "backup": write.backup_path.name,
            }
            for write in writes
        ],
        "applied": [],
        "in_flight": None,
    }


def _result_for(
    operation_id: str,
    operation_type: str,
    writes: Iterable[PreparedWrite],
    *,
    input_bundle_hash: str,
    expanded_bundle_hash: str,
    approval_hash: str,
) -> dict[str, Any]:
    prepared = list(writes)
    return {
        "schema": RESULT_SCHEMA,
        "operation_id": operation_id,
        "operation_type": operation_type,
        "bundle_sha256": input_bundle_hash,
        "expanded_bundle_sha256": expanded_bundle_hash,
        "approval_sha256": approval_hash,
        "status": "complete",
        "changed_paths": [write.relative_path for write in prepared],
        "hashes": {write.relative_path: write.content_sha256 for write in prepared},
        "modes": {write.relative_path: write.new_mode for write in prepared},
    }


def _validate_runtime_document_size(value: Any, *, label: str) -> None:
    size = len(_json_bytes(value))
    if size > MAX_TRANSACTION_RUNTIME_JSON_BYTES:
        raise TransactionValidationError(
            "TRANSACTION_RUNTIME_STATE_TOO_LARGE",
            f"{label} would be {size} bytes, above the "
            f"{MAX_TRANSACTION_RUNTIME_JSON_BYTES}-byte recovery limit",
        )


def _validate_journal_envelope(
    journal: Mapping[str, Any], writes: Iterable[PreparedWrite]
) -> None:
    """Prove every normal journal state remains inside recovery's reader cap."""

    prepared = list(writes)
    probe = json.loads(json.dumps(journal))
    probe["state"] = "rollback-failed"
    probe["applied"] = [write.relative_path for write in prepared]
    probe["completed_epoch"] = 9_999_999_999.999999
    probe["rolled_back_epoch"] = 9_999_999_999.999999
    probe["in_flight"] = max(
        (write.relative_path for write in prepared), key=len, default=None
    )
    probe["recovery_failures"] = [
        f"{write.relative_path}: " + ("x" * 1024) for write in prepared
    ]
    _validate_runtime_document_size(probe, label="transaction journal")


def _valid_journal_sha256(value: Any, *, nullable: bool = False) -> bool:
    if nullable and value is None:
        return True
    return (
        isinstance(value, str)
        and len(value) == 64
        and value == value.lower()
        and all(character in "0123456789abcdef" for character in value)
    )


def _read_recovery_backup_at(directory_fd: int, name: str, *, label: str) -> bytes:
    try:
        return _read_runtime_bytes_at(
            directory_fd,
            name,
            label=label,
            limit=MAX_RECOVERY_BACKUP_BYTES,
        )
    except TransactionRecoveryError as exc:
        raise TransactionRecoveryError("CORRUPT_JOURNAL", str(exc)) from exc


def _validated_journal_writes(journal: Mapping[str, Any]) -> list[RecoveryWrite]:
    """Validate journal write entries in pure CPU without reading backups or scanning vault dirs."""

    writes = journal.get("writes")
    operation_type = journal.get("operation_type")
    if (
        not isinstance(writes, list)
        or not writes
        or not isinstance(operation_type, str)
        or operation_type not in OPERATION_TYPES
    ):
        raise TransactionRecoveryError(
            "CORRUPT_JOURNAL", "journal has invalid writes or operation type"
        )
    if len(writes) > MAX_TRANSACTION_WRITES:
        raise TransactionRecoveryError(
            "CORRUPT_JOURNAL", "journal exceeds the supported write-count limit"
        )

    validated: list[RecoveryWrite] = []
    seen_casefold: dict[str, str] = {}
    for index, entry in enumerate(writes):
        if not isinstance(entry, dict):
            raise TransactionRecoveryError(
                "CORRUPT_JOURNAL", f"journal write {index} is not an object"
            )
        expected_backup = f"{index:04d}.original"
        if entry.get("backup") != expected_backup:
            raise TransactionRecoveryError(
                "CORRUPT_JOURNAL",
                f"journal write {index} has an invalid backup binding",
            )
        mode = entry.get("mode")
        if not isinstance(mode, str) or mode not in {"create", "replace"}:
            raise TransactionRecoveryError(
                "CORRUPT_JOURNAL", f"journal write {index} has an invalid mode"
            )
        supplied_path = entry.get("path")
        if (
            not isinstance(supplied_path, str)
            or not supplied_path
            or any(
                character in supplied_path for character in ("\x00", "\n", "\r", "\\")
            )
        ):
            raise TransactionRecoveryError(
                "CORRUPT_JOURNAL", f"journal write {index} has an invalid path"
            )
        parsed_path = PurePosixPath(supplied_path)
        if (
            parsed_path.is_absolute()
            or supplied_path in {"", "."}
            or ".." in parsed_path.parts
            or parsed_path.as_posix() != supplied_path
        ):
            raise TransactionRecoveryError(
                "CORRUPT_JOURNAL", f"journal write {index} has an invalid path"
            )
        if (
            unicodedata.normalize("NFC", supplied_path) != supplied_path
            or len(supplied_path.encode("utf-8")) > MAX_TRANSACTION_PATH_BYTES
        ):
            # Deliberately NOT mirroring _assert_portable_write_path here:
            # recovery must be able to roll back a journal written by a release
            # that still accepted such paths.
            raise TransactionRecoveryError(
                "CORRUPT_JOURNAL",
                f"journal write {index} has a non-portable path",
            )
        relative = supplied_path
        try:
            _validate_operation_write_scope(
                str(operation_type), relative, write_mode=mode, journal_replay=True
            )
        except TransactionError as exc:
            raise TransactionRecoveryError(
                "CORRUPT_JOURNAL", f"journal write {index} has an unsafe path: {exc}"
            ) from exc
        folded = _portable_name_key(relative)
        prior = seen_casefold.get(folded)
        if prior is not None:
            raise TransactionRecoveryError(
                "CORRUPT_JOURNAL",
                f"journal has duplicate or case-colliding paths: {prior}, {relative}",
            )
        seen_casefold[folded] = relative
        original_hash = entry.get("original_sha256")
        new_hash = entry.get("new_sha256")
        if not _valid_journal_sha256(
            original_hash, nullable=True
        ) or not _valid_journal_sha256(new_hash):
            raise TransactionRecoveryError(
                "CORRUPT_JOURNAL", f"journal write {index} has an invalid hash"
            )
        assert original_hash is None or isinstance(original_hash, str)
        assert isinstance(new_hash, str)
        original_mode = entry.get("original_mode")
        new_mode = entry.get("new_mode")
        if (
            (original_hash is None and original_mode is not None)
            or (
                original_hash is not None
                and (
                    not isinstance(original_mode, int)
                    or isinstance(original_mode, bool)
                    or not 0 <= original_mode <= 0o777
                )
            )
            or not isinstance(new_mode, int)
            or isinstance(new_mode, bool)
            or not 0 <= new_mode <= 0o777
        ):
            raise TransactionRecoveryError(
                "CORRUPT_JOURNAL", f"journal write {index} has invalid file modes"
            )
        if (
            folded.startswith(".raw/")
            and folded != ".raw/.manifest.json"
            and mode != "create"
        ):
            raise TransactionRecoveryError(
                "CORRUPT_JOURNAL",
                f"journal write {index} violates raw create-only policy",
            )
        validated.append(
            RecoveryWrite(
                relative_path=relative,
                original_sha256=original_hash,
                new_sha256=new_hash,
                original_mode=original_mode,
                new_mode=new_mode,
                backup_content=None,
            )
        )
    return validated


def _validated_recovery_writes(
    vault_root: Path,
    transaction: _OperationStore,
    journal: Mapping[str, Any],
    *,
    root_fd: int,
    meta_fd: int,
) -> list[RecoveryWrite]:
    """Preflight the complete journal and all backups before rollback mutates."""

    metadata_writes = _validated_journal_writes(journal)
    needs_backups = any(entry.original_sha256 is not None for entry in metadata_writes)
    backup_metadata = _runtime_entry_metadata(transaction.fd, "backups")
    backup_fd = transaction.backups_fd
    if backup_fd is None and (needs_backups or backup_metadata is not None):
        if backup_metadata is None or not stat.S_ISDIR(backup_metadata.st_mode):
            raise TransactionRecoveryError(
                "CORRUPT_JOURNAL", "journal backup path is not a safe directory"
            )
        backup_fd = transaction.open_backups(create=False)
        if backup_fd is None:
            raise TransactionRecoveryError(
                "CORRUPT_JOURNAL", "journal backup directory is unavailable"
            )

    validated: list[RecoveryWrite] = []
    total_backup_bytes = 0
    for index, entry in enumerate(metadata_writes):
        expected_backup = f"{index:04d}.original"
        try:
            _assert_no_existing_portable_alias(
                vault_root,
                entry.relative_path,
                root_fd=root_fd,
                meta_fd=meta_fd,
            )
        except TransactionValidationError as exc:
            raise TransactionRecoveryError(
                "CORRUPT_JOURNAL",
                f"journal write {index} conflicts with a portable vault path alias",
            ) from exc

        backup_content: bytes | None = None
        if entry.original_sha256 is not None:
            if backup_fd is None:
                raise TransactionRecoveryError(
                    "CORRUPT_JOURNAL", "required transaction backups are unavailable"
                )
            backup_content = _read_recovery_backup_at(
                backup_fd,
                expected_backup,
                label=f"transaction backup {expected_backup}",
            )
            total_backup_bytes += len(backup_content)
            if total_backup_bytes > MAX_RECOVERY_TOTAL_BACKUP_BYTES:
                raise TransactionRecoveryError(
                    "CORRUPT_JOURNAL",
                    "transaction backups exceed the recovery size limit",
                )
            if sha256_bytes(backup_content) != entry.original_sha256:
                raise TransactionRecoveryError(
                    "CORRUPT_JOURNAL",
                    f"transaction backup {expected_backup} is corrupt",
                )
        elif (
            backup_fd is not None
            and _runtime_entry_metadata(backup_fd, expected_backup) is not None
        ):
            raise TransactionRecoveryError(
                "CORRUPT_JOURNAL",
                f"create-only journal write {index} has an unexpected backup",
            )
        validated.append(
            RecoveryWrite(
                relative_path=entry.relative_path,
                original_sha256=entry.original_sha256,
                new_sha256=entry.new_sha256,
                original_mode=entry.original_mode,
                new_mode=entry.new_mode,
                backup_content=backup_content,
            )
        )
    return validated


def _recognized_in_flight(
    journal: Mapping[str, Any], writes: list[Any], applied_count: int
) -> bool:
    """Accept a missing, cleared, or next-entry ``in_flight`` journal marker."""
    if "in_flight" not in journal or journal["in_flight"] is None:
        return True
    return (
        applied_count < len(writes)
        and journal["in_flight"] == writes[applied_count].relative_path
    )


def _restore_journal(
    vault_root: Path,
    transaction: _OperationStore,
    journal: dict[str, Any],
    *,
    root_fd: int,
    meta_fd: int,
    pending_write_started: bool = True,
) -> None:
    """Restore every journal write that may have reached the vault.

    Writes run in journal order and each is journaled right after it lands, so
    only the ``applied`` prefix plus at most the next entry can have changed a
    target. Later entries never started; an external edit or delete of one is
    not this transaction's to undo or report. ``pending_write_started`` is
    false only when the in-process caller knows the next write never began.
    The journal also records ``in_flight`` immediately before each vault write
    and clears it once the write is journaled, so a rollback that fails or is
    interrupted, and later crash recovery, keep the same bound. A journal
    without that field predates it and treats the next entry as in flight.
    """
    writes = _validated_recovery_writes(
        vault_root,
        transaction,
        journal,
        root_fd=root_fd,
        meta_fd=meta_fd,
    )
    applied = journal.get("applied")
    if journal.get("state") == "prepared":
        # The journal moves to "applying" before the first vault write.
        reachable = 0
    elif (
        isinstance(applied, list)
        and len(applied) <= len(writes)
        and applied == [entry.relative_path for entry in writes[: len(applied)]]
        and _recognized_in_flight(journal, writes, len(applied))
    ):
        started = pending_write_started and journal.get("in_flight", True) is not None
        reachable = min(len(writes), len(applied) + int(started))
    else:
        # Unrecognized progress evidence: assume every write may have landed.
        reachable = len(writes)
    failures: list[str] = []

    def record_failure(relative: str, detail: object) -> None:
        # Journal diagnostics are durable but must remain inside the envelope
        # preflighted before mutation. Paths are already byte-bounded.
        failures.append(f"{relative}: {str(detail)[:1024]}")

    for entry in reversed(writes[:reachable]):
        try:
            relative = entry.relative_path
            original_hash = entry.original_sha256
            current_hash = _safe_hash(
                vault_root, relative, root_fd=root_fd, meta_fd=meta_fd
            )
            new_hash = entry.new_sha256
            if current_hash not in {original_hash, new_hash, None}:
                record_failure(relative, "content changed outside transaction")
                continue
            if original_hash is None:
                if current_hash is None:
                    continue
                if current_hash == new_hash and isinstance(new_hash, str):
                    _confined_vault_unlink(
                        vault_root,
                        relative,
                        expected_sha256=new_hash,
                        root_fd=root_fd,
                        meta_fd=meta_fd,
                    )
            else:
                assert entry.backup_content is not None
                if current_hash is None:
                    record_failure(
                        relative,
                        "replacement target is absent after the interrupted transaction",
                    )
                    continue
                _atomic_vault_write(
                    vault_root,
                    relative,
                    entry.backup_content,
                    mode=entry.original_mode,
                    root_fd=root_fd,
                    meta_fd=meta_fd,
                )
        except Exception as exc:  # recovery must aggregate every path failure
            record_failure(entry.relative_path, exc)
    if failures:
        journal["state"] = "rollback-failed"
        journal["recovery_failures"] = failures
        transaction.write_json("journal.json", journal)
        raise TransactionRecoveryError("ROLLBACK_FAILED", "; ".join(failures))
    journal["state"] = "rolled-back"
    journal["rolled_back_epoch"] = time.time()
    transaction.write_json("journal.json", journal)


def _validate_completed_result(
    vault_root: Path,
    result: Mapping[str, Any],
    *,
    error_type: type[TransactionError],
    code: str,
    root_fd: int | None = None,
    meta_fd: int | None = None,
) -> None:
    paths = result.get("changed_paths")
    hashes = result.get("hashes")
    modes = result.get("modes")
    if (
        not isinstance(paths, list)
        or any(not isinstance(path, str) for path in paths)
        or len(set(paths)) != len(paths)
        or not isinstance(hashes, dict)
        or not isinstance(modes, dict)
        or set(paths) != set(hashes)
        or set(paths) != set(modes)
    ):
        raise error_type(
            code, "completed operation result has invalid path/hash/mode coverage"
        )
    for relative in paths:
        expected_hash = hashes[relative]
        expected_mode = modes[relative]
        if (
            not isinstance(expected_hash, str)
            or len(expected_hash) != 64
            or any(character not in "0123456789abcdef" for character in expected_hash)
            or not isinstance(expected_mode, int)
            or isinstance(expected_mode, bool)
            or not 0 <= expected_mode <= 0o777
        ):
            raise error_type(
                code, f"completed operation result is invalid for {relative}"
            )
        try:
            actual_hash, actual_mode = _safe_file_state(
                vault_root, relative, root_fd=root_fd, meta_fd=meta_fd
            )
        except TransactionError as exc:
            raise error_type(
                code, f"cannot verify completed path {relative}: {exc}"
            ) from exc
        if actual_hash != expected_hash or actual_mode != expected_mode:
            raise error_type(
                code,
                f"completed operation path drifted: {relative} "
                f"(expected sha256={expected_hash} mode={expected_mode:04o}, "
                f"found sha256={actual_hash} mode={actual_mode})",
            )


def _validate_prior_result_metadata(
    operation_id: str, result: Any
) -> Mapping[str, Any]:
    """Validate retained identity and hashes before replay comparisons."""
    if (
        not isinstance(result, dict)
        or result.get("schema") != RESULT_SCHEMA
        or result.get("status") != "complete"
        or result.get("operation_id") != operation_id
        or not isinstance(result.get("operation_type"), str)
        or result.get("operation_type") not in OPERATION_TYPES
        or any(
            not _valid_journal_sha256(result.get(field))
            for field in (
                "bundle_sha256",
                "expanded_bundle_sha256",
                "approval_sha256",
            )
        )
    ):
        raise TransactionRecoveryError(
            "CORRUPT_RESULT",
            f"prior operation result metadata is invalid: {operation_id}",
        )
    return result


def _assert_transaction_namespaces(
    lock: MutationLock,
    runtime: _RuntimeStore,
    operation: _OperationStore | None = None,
) -> None:
    lock.assert_vault_root_current()
    lock.assert_runtime_namespace_current()
    runtime.assert_current()
    if operation is not None:
        operation.assert_current()


def _validate_result_journal_correlation(
    operation_name: str,
    result: Mapping[str, Any],
    journal: Mapping[str, Any],
    writes: Sequence[RecoveryWrite],
) -> None:
    expected_paths = [entry.relative_path for entry in writes]
    expected_hashes = {entry.relative_path: entry.new_sha256 for entry in writes}
    expected_modes = {entry.relative_path: entry.new_mode for entry in writes}
    expected_fields = {
        "operation_type": journal.get("operation_type"),
        "bundle_sha256": journal.get("input_bundle_sha256"),
        "expanded_bundle_sha256": journal.get("expanded_bundle_sha256"),
        "approval_sha256": journal.get("approval_sha256"),
    }
    if (
        any(not isinstance(value, str) for value in expected_fields.values())
        or any(result.get(key) != value for key, value in expected_fields.items())
        or result.get("changed_paths") != expected_paths
        or result.get("hashes") != expected_hashes
        or result.get("modes") != expected_modes
    ):
        raise TransactionRecoveryError(
            "CORRUPT_RESULT",
            f"transaction {operation_name} result does not match its journal",
        )


def _validate_replay_evidence(
    operation: _OperationStore,
    result: Mapping[str, Any],
    *,
    operation_id: str,
    operation_type: str,
) -> None:
    """Bind completed replay to its retained journal and expanded write plan."""

    def corrupt(message: str) -> None:
        raise TransactionRecoveryError("CORRUPT_RESULT", message)

    if not operation.exists("journal.json") or not operation.exists("bundle.json"):
        corrupt("completed replay requires its retained journal and bundle")
    journal = operation.read_json("journal.json", label=f"transaction {operation_id} journal")
    if (
        not isinstance(journal, dict)
        or journal.get("schema") != JOURNAL_SCHEMA
        or journal.get("operation_id") != operation_id
        or journal.get("operation_type") != operation_type
        or not isinstance(journal.get("state"), str)
        # A result is written only after every write was applied, so a
        # retained "prepared" journal cannot belong to a completed operation.
        or journal.get("state") not in {"applying", "complete"}
        or result.get("status") != "complete"
        or result.get("operation_id") != operation_id
        or result.get("operation_type") != operation_type
    ):
        corrupt("completed replay has an invalid journal or result identity")
    writes = _validated_journal_writes(journal)
    _validate_result_journal_correlation(operation_id, result, journal, writes)
    saved = _read_runtime_json_at(
        operation.fd, "bundle.json", label=f"transaction {operation_id} bundle",
        limit=MAX_TRANSACTION_BUNDLE_BYTES,
    )
    if (
        not isinstance(saved, dict)
        or saved.get("schema") != BUNDLE_SCHEMA
        or saved.get("operation_id") != operation_id
        or saved.get("operation_type") != operation_type
    ):
        corrupt("completed replay has an invalid retained bundle")
    try:
        saved_hash = _canonical_json_hash(saved)
    except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise TransactionRecoveryError("CORRUPT_RESULT", "retained bundle cannot be hashed") from exc
    if saved_hash != journal.get("expanded_bundle_sha256"):
        corrupt("retained bundle differs from the completed journal")
    raw_writes = saved.get("writes")
    expected = saved.get("expected_hashes")
    if not isinstance(raw_writes, list) or len(raw_writes) != len(writes) or not isinstance(expected, dict):
        corrupt("completed write coverage differs from the retained bundle")
    try:
        expected = {_normalize_vault_path(path): value for path, value in expected.items()}
        for raw, entry, recorded in zip(raw_writes, writes, journal["writes"]):
            if not isinstance(raw, dict):
                corrupt("retained bundle contains an invalid write")
            path = _normalize_vault_path(raw.get("path"))
            if "content" in raw and "content_file" not in raw:
                content = raw["content"]
                if not isinstance(content, str):
                    corrupt("retained inline content is not text")
                digest = sha256_bytes(content.encode("utf-8"))
            elif "content_file" in raw and "content" not in raw:
                # File-backed writes were hash-bound before the original apply.
                # Their source need not survive after completion.
                digest = raw.get("sha256")
            else:
                corrupt("retained write has invalid content coverage")
            if (
                path != entry.relative_path
                or raw.get("mode") != recorded.get("mode")
                or path not in expected
                or expected[path] != entry.original_sha256
                or digest != entry.new_sha256
            ):
                corrupt("completed write metadata differs from its retained bundle")
    except (TransactionValidationError, TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise TransactionRecoveryError("CORRUPT_RESULT", "retained write plan is invalid") from exc


def _recover_incomplete_locked(
    vault_root: Path,
    lock: MutationLock,
    runtime: _RuntimeStore,
    *,
    only_operation_names: Sequence[str] | None = None,
) -> list[str]:
    recovered: list[str] = []
    _assert_transaction_namespaces(lock, runtime)
    target_names = (
        list(only_operation_names)
        if only_operation_names is not None
        else runtime.operation_names()
    )
    for operation_name in target_names:
        safe_operation_id(operation_name)
        if runtime.transactions_fd is None:
            break
        metadata = _runtime_entry_metadata(runtime.transactions_fd, operation_name)
        if metadata is None:
            continue
        if not stat.S_ISDIR(metadata.st_mode):
            raise TransactionRecoveryError(
                "CORRUPT_RUNTIME_STATE", f"unsafe transaction entry: {operation_name}"
            )
        operation = runtime.open_operation(operation_name, create=False)
        if operation is None:
            continue
        with operation:
            _assert_transaction_namespaces(lock, runtime, operation)
            journal_exists = operation.exists("journal.json")
            result_exists = operation.exists("changed-paths.json")
            if not journal_exists:
                if result_exists:
                    operation.read_json(
                        "changed-paths.json",
                        label=f"transaction {operation_name} result",
                    )
                    _assert_transaction_namespaces(lock, runtime, operation)
                    continue
                runtime.remove_operation(operation)
                recovered.append(operation_name)
                continue
            journal = operation.read_json(
                "journal.json", label=f"transaction {operation_name} journal"
            )
            _assert_transaction_namespaces(lock, runtime, operation)
            if not isinstance(journal, dict) or journal.get("schema") != JOURNAL_SCHEMA:
                raise TransactionRecoveryError(
                    "CORRUPT_JOURNAL",
                    f"transaction {operation_name} has an invalid journal",
                )
            if result_exists:
                writes = _validated_journal_writes(journal)
                result = operation.read_json(
                    "changed-paths.json",
                    label=f"transaction {operation_name} result",
                )
                if (
                    not isinstance(result, dict)
                    or result.get("schema") != RESULT_SCHEMA
                    or result.get("status") != "complete"
                    or result.get("operation_id") != operation_name
                ):
                    raise TransactionRecoveryError(
                        "CORRUPT_RESULT",
                        f"transaction {operation_name} has an invalid result",
                    )
                _validate_result_journal_correlation(
                    operation_name, result, journal, writes
                )
                if journal.get("state") != "complete":
                    _validate_completed_result(
                        vault_root,
                        result,
                        error_type=TransactionRecoveryError,
                        code="RESULT_DRIFT",
                        root_fd=runtime.root_fd,
                        meta_fd=runtime.meta_fd,
                    )
                    journal["state"] = "complete"
                    journal["completed_epoch"] = time.time()
                    operation.write_json("journal.json", journal)
                    recovered.append(operation_name)
                _assert_transaction_namespaces(lock, runtime, operation)
                continue
            if journal.get("state") in {"prepared", "applying", "rollback-failed"}:
                _restore_journal(
                    vault_root,
                    operation,
                    journal,
                    root_fd=runtime.root_fd,
                    meta_fd=runtime.meta_fd,
                )
                recovered.append(operation_name)
            elif journal.get("state") == "complete":
                input_hash = journal.get("input_bundle_sha256")
                expanded_hash = journal.get("expanded_bundle_sha256")
                approval_hash = journal.get("approval_sha256")
                if (
                    not isinstance(input_hash, str)
                    or not isinstance(expanded_hash, str)
                    or not isinstance(approval_hash, str)
                ):
                    raise TransactionRecoveryError(
                        "COMPLETE_RESULT_MISSING",
                        f"transaction {operation_name} completed without a recoverable result",
                    )
                writes = _validated_journal_writes(journal)
                for index, entry in enumerate(writes):
                    try:
                        _assert_no_existing_portable_alias(
                            vault_root,
                            entry.relative_path,
                            root_fd=runtime.root_fd,
                            meta_fd=runtime.meta_fd,
                        )
                    except TransactionValidationError as exc:
                        raise TransactionRecoveryError(
                            "CORRUPT_JOURNAL",
                            f"journal write {index} conflicts with a portable vault path alias",
                        ) from exc
                hashes = {entry.relative_path: entry.new_sha256 for entry in writes}
                if any(
                    _safe_hash(
                        vault_root,
                        path,
                        root_fd=runtime.root_fd,
                        meta_fd=runtime.meta_fd,
                    )
                    != digest
                    for path, digest in hashes.items()
                ):
                    raise TransactionRecoveryError(
                        "COMPLETE_RESULT_MISSING",
                        f"transaction {operation_name} result cannot be reconstructed",
                    )
                result = {
                    "schema": RESULT_SCHEMA,
                    "operation_id": operation_name,
                    "operation_type": journal.get("operation_type"),
                    "bundle_sha256": input_hash,
                    "expanded_bundle_sha256": expanded_hash,
                    "approval_sha256": approval_hash,
                    "status": "complete",
                    "changed_paths": list(hashes),
                    "hashes": hashes,
                    "modes": {entry.relative_path: entry.new_mode for entry in writes},
                }
                _validate_completed_result(
                    vault_root,
                    result,
                    error_type=TransactionRecoveryError,
                    code="RESULT_DRIFT",
                    root_fd=runtime.root_fd,
                    meta_fd=runtime.meta_fd,
                )
                operation.write_json("changed-paths.json", result)
                recovered.append(operation_name)
            _assert_transaction_namespaces(lock, runtime, operation)
    return recovered


def recover_incomplete(
    vault_root: Path,
    *,
    mutation_lock: MutationLock | None = None,
) -> list[str]:
    """Recover interrupted operations using only lock-derived directory descriptors."""

    vault = canonical(vault_root)
    if mutation_lock is None:
        with MutationLock(vault) as held_lock:
            with _RuntimeStore.from_lock(held_lock, create=False) as runtime:
                recovered = _recover_incomplete_locked(vault, held_lock, runtime)
                if runtime.transactions_fd is not None:
                    runtime.write_active_state([])
                return recovered
    if mutation_lock.vault_root != vault or not mutation_lock.acquired:
        raise TransactionError(
            "LOCK_NOT_HELD", "recovery requires the held lock for the selected vault"
        )
    with _RuntimeStore.from_lock(mutation_lock, create=False) as runtime:
        recovered = _recover_incomplete_locked(vault, mutation_lock, runtime)
        if runtime.transactions_fd is not None:
            runtime.write_active_state([])
        return recovered


def prune_transactions(
    vault_root: Path | str,
    *,
    keep_last: int = 64,
    apply: bool = False,
    approve: Callable[[Sequence[str]], None] | None = None,
    timeout: float = 10.0,
    stale_after: float = 3600.0,
) -> dict[str, Any]:
    """Prune oldest completed or rolled-back transaction dirs without hitting the 4,096 cap.

    Never removes active/incomplete journals or any operation with a pending Git
    checkpoint (``checkpoint.pending.json``). ``approve`` receives the exact
    operations, under the lock and before the first deletion; it returns only
    when a person approved them.
    """

    if isinstance(keep_last, bool) or not isinstance(keep_last, int) or keep_last < 0:
        raise TransactionValidationError(
            "INVALID_PRUNE_KEEP", "keep_last must be a non-negative integer"
        )
    vault = canonical(vault_root)
    if not apply:
        # Strictly read-only dry-run: works on read-only mounts and native
        # Windows without creating .vault-meta/ or taking MutationLock.
        tx_dir = vault / ".vault-meta" / "transactions"
        if (
            (vault / ".vault-meta").is_symlink()
            or tx_dir.is_symlink()
            or not tx_dir.is_dir()
        ):
            return {
                "schema": "claude-obsidian.transaction-prune.v1",
                "status": "noop",
                "total_operations": 0,
                "prunable_count": 0,
                "pruned_count": 0,
                "retained_count": 0,
                "prunable_operations": [],
            }
        active_ids_ro: set[str] = set()
        try:
            active_raw = read_vault_regular(
                vault,
                f".vault-meta/{ACTIVE_STATE_NAME}",
                limit=256 * 1024,
                missing_ok=True,
            )
            if active_raw is not None:
                active_doc = _strict_json_loads(active_raw.decode("utf-8"))
                if isinstance(active_doc, dict) and isinstance(
                    active_doc.get("active"), list
                ):
                    active_ids_ro = {
                        item
                        for item in active_doc["active"]
                        if isinstance(item, str)
                    }
        except (TransactionError, UnicodeDecodeError, ValueError):
            pass
        entries_ro: list[tuple[float, str, bool]] = []
        with os.scandir(tx_dir) as iterator:
            for entry in iterator:
                name = entry.name
                if name.startswith("."):
                    continue
                try:
                    safe_operation_id(name)
                except TransactionValidationError:
                    continue
                if not entry.is_dir(follow_symlinks=False):
                    continue
                op_path = tx_dir / name
                # A checkpoint of several operations finishes one directory at a
                # time, so a pending marker protects this one even when its own
                # final record exists. The next checkpoint clears the marker.
                pending_cp = op_path / "checkpoint.pending.json"
                has_pending_cp = pending_cp.exists() or pending_cp.is_symlink()
                prunable = False
                sort_epoch = 0.0
                if name not in active_ids_ro and not has_pending_cp:
                    try:
                        journal_raw = read_vault_regular(
                            vault,
                            f".vault-meta/transactions/{name}/journal.json",
                            limit=MAX_TRANSACTION_RUNTIME_JSON_BYTES,
                            missing_ok=True,
                        )
                    except TransactionError:
                        journal_raw = None
                    journal = None
                    if journal_raw is not None:
                        try:
                            journal = _strict_json_loads(journal_raw.decode("utf-8"))
                        except (UnicodeDecodeError, ValueError):
                            journal = None
                    state = journal.get("state") if isinstance(journal, dict) else None
                    has_receipt = (op_path / "changed-paths.json").is_file() and not (
                        op_path / "changed-paths.json"
                    ).is_symlink()
                    is_terminal = state == "rolled-back" or (
                        state == "complete" and has_receipt
                    )
                    if isinstance(journal, dict) and is_terminal:
                        prunable = True
                        raw_epoch = None
                        for epoch_key in ("completed_epoch", "created_epoch", "started_epoch"):
                            candidate_epoch = journal.get(epoch_key)
                            if isinstance(candidate_epoch, (int, float)) and not isinstance(candidate_epoch, bool):
                                raw_epoch = float(candidate_epoch)
                                break
                        if raw_epoch is not None:
                            sort_epoch = raw_epoch
                        else:
                            try:
                                sort_epoch = entry.stat(follow_symlinks=False).st_mtime
                            except OSError:
                                sort_epoch = 0.0
                entries_ro.append((sort_epoch, name, prunable))
        prunable_ro = sorted(
            [(epoch, name) for epoch, name, ok in entries_ro if ok],
            key=lambda item: (item[0], item[1]),
        )
        to_prune_ro = [
            name
            for _epoch, name in (
                prunable_ro[:-keep_last] if keep_last > 0 else prunable_ro
            )
        ]
        return {
            "schema": "claude-obsidian.transaction-prune.v1",
            "status": "dry-run",
            "total_operations": len(entries_ro),
            "prunable_count": len(to_prune_ro),
            "pruned_count": 0,
            "retained_count": len(entries_ro) - len(to_prune_ro),
            "prunable_operations": to_prune_ro,
        }
    _require_write_platform()
    with MutationLock(vault, timeout=timeout, stale_after=stale_after) as lock:
        with _RuntimeStore.from_lock(lock, create=False) as runtime:
            if runtime.transactions_fd is None:
                return {
                    "schema": "claude-obsidian.transaction-prune.v1",
                    "status": "noop",
                    "total_operations": 0,
                    "prunable_count": 0,
                    "pruned_count": 0,
                    "retained_count": 0,
                    "prunable_operations": [],
                }
            # Stream directly through a fresh descriptor without MAX_TRANSACTION_RUNTIME_ENTRIES
            # so vaults that already passed 4,096 legacy operations can unbrick.
            active_state = runtime.read_active_state()
            active_ids = (
                set(active_state["active"]) if active_state is not None else set()
            )
            scan_fd = _open_runtime_directory_at(
                runtime.meta_fd, "transactions", create=False
            )
            entries_info: list[tuple[float, str, bool]] = []
            try:
                with os.scandir(scan_fd) as iterator:
                    for entry in iterator:
                        name = entry.name
                        if name.startswith("."):
                            continue
                        try:
                            safe_operation_id(name)
                        except TransactionValidationError:
                            continue
                        if not entry.is_dir(follow_symlinks=False):
                            continue
                        op = runtime.open_operation(name, create=False)
                        if op is None:
                            continue
                        with op:
                            has_pending_cp = op.exists("checkpoint.pending.json")
                            prunable = False
                            sort_epoch = 0.0
                            if (
                                name not in active_ids
                                and not has_pending_cp
                                and op.exists("journal.json")
                            ):
                                try:
                                    journal = op.read_json(
                                        "journal.json", label=f"transaction {name} journal"
                                    )
                                except TransactionRecoveryError:
                                    journal = None
                                state = journal.get("state") if isinstance(journal, dict) else None
                                is_terminal = (
                                    state == "rolled-back"
                                    or (state == "complete" and op.exists("changed-paths.json"))
                                )
                                if isinstance(journal, dict) and is_terminal:
                                    prunable = True
                                    raw_epoch = None
                                    for epoch_key in ("completed_epoch", "created_epoch", "started_epoch"):
                                        candidate_epoch = journal.get(epoch_key)
                                        if isinstance(candidate_epoch, (int, float)) and not isinstance(candidate_epoch, bool):
                                            raw_epoch = float(candidate_epoch)
                                            break
                                    if raw_epoch is not None:
                                        sort_epoch = raw_epoch
                                    else:
                                        try:
                                            sort_epoch = os.fstat(op.fd).st_mtime
                                        except OSError:
                                            sort_epoch = 0.0
                            entries_info.append((sort_epoch, name, prunable))
            finally:
                try:
                    os.close(scan_fd)
                except OSError:
                    pass

            prunable_ops = sorted(
                [(epoch, name) for epoch, name, ok in entries_info if ok],
                key=lambda item: (item[0], item[1]),
            )
            to_prune = [
                name
                for _epoch, name in (
                    prunable_ops[:-keep_last] if keep_last > 0 else prunable_ops
                )
            ]
            if to_prune:
                if approve is None:
                    raise TransactionValidationError(
                        "PRUNE_APPROVAL_REQUIRED",
                        "deleting transaction records needs a person's approval",
                    )
                approve(to_prune)
            pruned = 0
            for name in to_prune:
                op = runtime.open_operation(name, create=False)
                if op is None:
                    continue
                with op:
                    runtime.remove_operation(op)
                    pruned += 1
            return {
                "schema": "claude-obsidian.transaction-prune.v1",
                "status": "pruned" if pruned else "noop",
                "total_operations": len(entries_info),
                "prunable_count": len(to_prune),
                "pruned_count": pruned,
                "retained_count": len(entries_info) - pruned,
                "prunable_operations": to_prune,
            }


def inspect_bundle(
    vault_root: Path | str,
    bundle_or_path: Mapping[str, Any] | Path | str,
) -> dict[str, Any]:
    """Validate and summarize a bundle without mutating the vault."""

    vault = canonical(vault_root)
    if vault.exists() and not vault.is_dir():
        raise TransactionValidationError(
            "VAULT_NOT_DIRECTORY", f"vault is not a directory: {shown_path(vault)}"
        )
    if not vault.exists() and not vault.parent.is_dir():
        raise TransactionValidationError(
            "VAULT_PARENT_MISSING", f"vault parent does not exist: {vault.parent}"
        )
    _assert_no_portable_vault_root_alias(vault)
    bundle, bundle_dir = _load_bundle(bundle_or_path)
    if bundle.get("schema") != BUNDLE_SCHEMA:
        raise TransactionValidationError(
            "INVALID_BUNDLE_SCHEMA", f"bundle must declare schema={BUNDLE_SCHEMA!r}"
        )
    operation_id = safe_operation_id(bundle.get("operation_id"))
    operation_type = _require_operation_type(bundle)
    root_fd: int | None = None
    if vault.exists() and _supports_confined_dirfd():
        try:
            root_fd = os.open(vault, directory_open_flags())
        except OSError as exc:
            raise TransactionValidationError(
                "UNSAFE_VAULT_IDENTITY", f"cannot pin vault directory: {exc}"
            ) from exc
    vault_identity = _vault_object_identity(vault, root_fd=root_fd)
    try:
        _safe_directory(vault, ".vault-meta", create=False)
        expanded = _expand_managed_metadata(vault, bundle, bundle_dir, root_fd=root_fd)
        with tempfile.TemporaryDirectory(
            prefix="claude-obsidian-inspect-"
        ) as directory:
            prepared = _prepare_writes(
                vault,
                expanded,
                bundle_dir,
                Path(directory),
                root_fd=root_fd,
            )
        recheck_identity = root_fd is not None or not _supports_confined_dirfd()
        if recheck_identity and _vault_object_identity(vault) != vault_identity:
            raise TransactionValidationError(
                "VAULT_IDENTITY_CHANGED", "vault changed while the plan was inspected"
            )
    finally:
        if root_fd is not None:
            os.close(root_fd)
    expanded_hash = _canonical_json_hash(expanded)
    return {
        "schema": "claude-obsidian.transaction-plan.v1",
        "operation_id": operation_id,
        "operation_type": operation_type,
        "valid": True,
        "changed_paths": [write.relative_path for write in prepared],
        "hashes": {write.relative_path: write.content_sha256 for write in prepared},
        "modes": {write.relative_path: write.new_mode for write in prepared},
        "input_bundle_sha256": _canonical_json_hash(bundle),
        "expanded_bundle_sha256": expanded_hash,
        "vault_identity": vault_identity,
        "artifact_checks": {
            write.relative_path: (
                "json-canvas-1.0-fields-and-product-policy; native-rendering-unverified"
                if write.relative_path.lower().endswith(".canvas")
                else "utf8-and-controls-only; native-yaml-and-formulas-unverified"
            )
            for write in prepared
            if write.relative_path.lower().endswith((".canvas", ".base"))
        },
        "approval_sha256": plan_approval_sha256(
            vault, expanded, prepared, vault_identity=vault_identity
        ),
    }


def apply_bundle(
    vault_root: Path | str,
    bundle_or_path: Mapping[str, Any] | Path | str,
    *,
    timeout: float = 10.0,
    stale_after: float = 3600.0,
    fail_after: int | None = None,
    progress: Callable[[str, int], None] | None = None,
    approved_plan_sha256: str | None = None,
    reviewed_vault_identity: Mapping[str, Any] | None = None,
    expected_current_vault_identity: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    _require_write_platform()
    vault = canonical(vault_root)
    if not vault.is_dir():
        raise TransactionValidationError(
            "VAULT_MISSING", f"vault does not exist: {vault}"
        )
    bundle, bundle_dir = _load_bundle(bundle_or_path)
    if bundle.get("schema") != BUNDLE_SCHEMA:
        raise TransactionValidationError(
            "INVALID_BUNDLE_SCHEMA", f"bundle must declare schema={BUNDLE_SCHEMA!r}"
        )
    operation_id = safe_operation_id(bundle.get("operation_id"))
    operation_type = _require_operation_type(bundle)
    input_bundle_hash = _canonical_json_hash(bundle)

    # Reject a stale/wrong approval without creating runtime state whenever
    # this is not an idempotent replay of an already-recorded operation.
    preview_result = (
        vault / ".vault-meta" / "transactions" / operation_id / "changed-paths.json"
    )
    if (reviewed_vault_identity is None) != (expected_current_vault_identity is None):
        raise TransactionValidationError(
            "INVALID_VAULT_TRANSITION",
            "reviewed and current vault identities must be supplied together",
        )
    if reviewed_vault_identity is not None and (
        operation_type != "setup"
        or not _valid_absent_vault_identity(reviewed_vault_identity, leaf=vault.name)
        or expected_current_vault_identity is None
        or not _valid_existing_vault_identity(expected_current_vault_identity)
    ):
        raise TransactionValidationError(
            "INVALID_VAULT_TRANSITION",
            "identity transitions are permitted only from the reviewed absent Init root",
        )
    if reviewed_vault_identity is not None and approved_plan_sha256 is None:
        raise TransactionValidationError(
            "PLAN_APPROVAL_REQUIRED",
            "a reviewed vault identity requires its approved plan hash",
        )
    if (
        approved_plan_sha256 is not None
        and reviewed_vault_identity is None
        and not preview_result.is_file()
    ):
        prelock_approval = inspect_bundle(vault, bundle_or_path)["approval_sha256"]
        if not hmac.compare_digest(approved_plan_sha256, str(prelock_approval)):
            raise TransactionValidationError(
                "PLAN_CHANGED",
                "the transaction or selected vault differs from the reviewed approval_sha256",
            )

    vault_label = str(vault)
    with guard_termination(), MutationLock(
        vault,
        timeout=timeout,
        stale_after=stale_after,
        expected_root_parent_identity=reviewed_vault_identity,
    ) as mutation_lock:
        with _RuntimeStore.from_lock(mutation_lock, create=True) as runtime:
            _assert_transaction_namespaces(mutation_lock, runtime)
            current_vault_identity = _vault_object_identity(
                vault, root_fd=runtime.root_fd
            )
            if (
                expected_current_vault_identity is not None
                and dict(expected_current_vault_identity) != current_vault_identity
            ):
                raise TransactionValidationError(
                    "PLAN_CHANGED",
                    "the current vault directory object differs from the apply transition",
                )
            if reviewed_vault_identity is not None:
                assert mutation_lock._root_parent_fd is not None
                parent_identity = os.fstat(mutation_lock._root_parent_fd)
                if (
                    reviewed_vault_identity["parent_device"] != parent_identity.st_dev
                    or reviewed_vault_identity["parent_inode"] != parent_identity.st_ino
                    or reviewed_vault_identity["leaf"] != mutation_lock._root_name
                ):
                    raise TransactionValidationError(
                        "PLAN_CHANGED",
                        "the reviewed absent vault slot differs from the apply transition",
                    )
            approval_vault_identity = (
                dict(reviewed_vault_identity)
                if reviewed_vault_identity is not None
                else current_vault_identity
            )
            prior_operation = runtime.open_operation(operation_id, create=False)
            if prior_operation is not None:
                with prior_operation:
                    if prior_operation.exists("changed-paths.json"):
                        prior = prior_operation.read_json(
                            "changed-paths.json",
                            label=f"transaction {operation_id} result",
                        )
                        prior = _validate_prior_result_metadata(operation_id, prior)
                        if prior.get("bundle_sha256") != input_bundle_hash:
                            raise TransactionConflict(
                                "OPERATION_ID_REUSED",
                                f"operation_id {operation_id!r} already completed with another bundle",
                            )
                        if approved_plan_sha256 is not None and not hmac.compare_digest(
                            approved_plan_sha256,
                            str(prior.get("approval_sha256", "")),
                        ):
                            raise TransactionValidationError(
                                "PLAN_CHANGED",
                                "the completed transaction differs from the approved vault-bound plan",
                            )
                        _validate_replay_evidence(
                            prior_operation,
                            prior,
                            operation_id=operation_id,
                            operation_type=operation_type,
                        )
                        _validate_completed_result(
                            vault,
                            prior,
                            error_type=TransactionConflict,
                            code="OPERATION_RESULT_DRIFT",
                            root_fd=runtime.root_fd,
                            meta_fd=runtime.meta_fd,
                        )
                        _assert_transaction_namespaces(
                            mutation_lock, runtime, prior_operation
                        )
                        replay_active = runtime.read_active_state()
                        if replay_active is not None:
                            _recover_incomplete_locked(
                                vault,
                                mutation_lock,
                                runtime,
                                only_operation_names=replay_active["active"],
                            )
                        else:
                            _recover_incomplete_locked(vault, mutation_lock, runtime)
                        runtime.write_active_state([])
                        return prior

            active_state = runtime.read_active_state()
            if active_state is not None:
                _recover_incomplete_locked(
                    vault,
                    mutation_lock,
                    runtime,
                    only_operation_names=active_state["active"],
                )
                runtime.write_active_state([])
            else:
                _recover_incomplete_locked(vault, mutation_lock, runtime)
                runtime.write_active_state([])
            _assert_transaction_namespaces(mutation_lock, runtime)
            bundle = _expand_managed_metadata(
                vault,
                bundle,
                bundle_dir,
                root_fd=runtime.root_fd,
                meta_fd=runtime.meta_fd,
            )
            expanded_bundle_hash = _canonical_json_hash(bundle)

            existing = runtime.open_operation(operation_id, create=False)
            if existing is not None:
                with existing:
                    journal = existing.read_json(
                        "journal.json", label=f"transaction {operation_id} journal"
                    )
                    if (
                        isinstance(journal, dict)
                        and journal.get("state") == "rolled-back"
                        and journal.get("input_bundle_sha256") == input_bundle_hash
                    ):
                        runtime.remove_operation(existing)
                    else:
                        raise TransactionRecoveryError(
                            "INCOMPLETE_TRANSACTION_DIRECTORY",
                            "transaction directory exists without a recoverable result: "
                            f"{operation_id}",
                        )

            runtime.mark_active(operation_id)
            operation = runtime.open_operation(operation_id, create=True)
            if operation is None:
                runtime.clear_active(operation_id)
                raise TransactionRecoveryError(
                    "CORRUPT_RUNTIME_STATE", "cannot create transaction runtime"
                )
            with operation:
                try:
                    backups_fd = operation.open_backups(create=True)
                    if backups_fd is None:
                        raise TransactionRecoveryError(
                            "CORRUPT_RUNTIME_STATE", "cannot create transaction backups"
                        )
                    prepared = _prepare_writes(
                        vault,
                        bundle,
                        bundle_dir,
                        None,
                        backups_fd=backups_fd,
                        root_fd=runtime.root_fd,
                        meta_fd=runtime.meta_fd,
                    )
                    _assert_transaction_namespaces(mutation_lock, runtime, operation)
                    approval_hash = plan_approval_sha256(
                        vault,
                        bundle,
                        prepared,
                        vault_label=vault_label,
                        vault_identity=approval_vault_identity,
                    )
                    if approved_plan_sha256 is not None and not hmac.compare_digest(
                        approved_plan_sha256, approval_hash
                    ):
                        raise TransactionValidationError(
                            "PLAN_CHANGED",
                            "the transaction, file modes, or selected vault differs from the reviewed approval_sha256",
                        )
                    journal = _journal_for(
                        operation_id,
                        operation_type,
                        prepared,
                        input_bundle_hash=input_bundle_hash,
                        expanded_bundle_hash=expanded_bundle_hash,
                        approval_hash=approval_hash,
                    )
                    result = _result_for(
                        operation_id,
                        operation_type,
                        prepared,
                        input_bundle_hash=input_bundle_hash,
                        expanded_bundle_hash=expanded_bundle_hash,
                        approval_hash=approval_hash,
                    )
                    _validate_journal_envelope(journal, prepared)
                    _validate_runtime_document_size(
                        result, label="completed-operation result"
                    )
                    operation.write_bundle(bundle)
                    _assert_transaction_namespaces(mutation_lock, runtime, operation)
                except BaseException:
                    runtime.remove_operation(operation)
                    runtime.clear_active(operation_id)
                    raise

                operation.write_json("journal.json", journal)
                journal["state"] = "applying"
                operation.write_json("journal.json", journal)
                _assert_transaction_namespaces(mutation_lock, runtime, operation)

                pending_write_started = False
                try:
                    _assert_read_preconditions(
                        vault,
                        bundle,
                        root_fd=runtime.root_fd,
                        meta_fd=runtime.meta_fd,
                    )
                    for index, write in enumerate(prepared, start=1):
                        pending_write_started = False
                        _assert_transaction_namespaces(
                            mutation_lock, runtime, operation
                        )
                        current_hash, current_mode = _safe_file_state(
                            vault,
                            write.relative_path,
                            root_fd=runtime.root_fd,
                            meta_fd=runtime.meta_fd,
                        )
                        if current_hash != write.original_sha256:
                            raise TransactionConflict(
                                "EXPECTED_HASH_MISMATCH",
                                f"{write.relative_path} changed before it could be applied",
                            )
                        if current_mode != write.original_mode:
                            raise TransactionConflict(
                                "EXPECTED_MODE_MISMATCH",
                                f"{write.relative_path} mode changed before it could be applied",
                            )
                        _assert_no_existing_portable_alias(
                            vault,
                            write.relative_path,
                            root_fd=runtime.root_fd,
                            meta_fd=runtime.meta_fd,
                        )
                        # Journal the boundary first so recovery never treats
                        # a write that did not begin as one that may have landed.
                        journal["in_flight"] = write.relative_path
                        operation.write_json("journal.json", journal)
                        pending_write_started = True
                        _atomic_vault_write(
                            vault,
                            write.relative_path,
                            write.content,
                            mode=write.new_mode,
                            root_fd=runtime.root_fd,
                            meta_fd=runtime.meta_fd,
                        )
                        journal["applied"].append(write.relative_path)
                        journal["in_flight"] = None
                        pending_write_started = False
                        _assert_no_existing_portable_alias(
                            vault,
                            write.relative_path,
                            root_fd=runtime.root_fd,
                            meta_fd=runtime.meta_fd,
                        )
                        operation.write_json("journal.json", journal)
                        _assert_transaction_namespaces(
                            mutation_lock, runtime, operation
                        )
                        if progress is not None:
                            progress(write.relative_path, index)
                            _assert_transaction_namespaces(
                                mutation_lock, runtime, operation
                            )
                        if fail_after is not None and index == fail_after:
                            raise RuntimeError(f"injected failure after write {index}")
                except BaseException:
                    _restore_journal(
                        vault,
                        operation,
                        journal,
                        root_fd=runtime.root_fd,
                        meta_fd=runtime.meta_fd,
                        pending_write_started=pending_write_started,
                    )
                    runtime.clear_active(operation_id)
                    raise

                try:
                    _validate_completed_result(
                        vault,
                        result,
                        error_type=TransactionRecoveryError,
                        code="RESULT_DRIFT",
                        root_fd=runtime.root_fd,
                        meta_fd=runtime.meta_fd,
                    )
                    _assert_transaction_namespaces(mutation_lock, runtime, operation)
                except BaseException:
                    _restore_journal(
                        vault,
                        operation,
                        journal,
                        root_fd=runtime.root_fd,
                        meta_fd=runtime.meta_fd,
                    )
                    runtime.clear_active(operation_id)
                    raise
                operation.write_json("changed-paths.json", result)
                journal["state"] = "complete"
                journal["completed_epoch"] = time.time()
                operation.write_json("journal.json", journal)
                runtime.clear_active(operation_id)
                _assert_transaction_namespaces(mutation_lock, runtime, operation)
                return result
