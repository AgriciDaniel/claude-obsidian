"""Vault-root discovery and path-containment helpers."""

from __future__ import annotations

import contextlib
import errno
import json
import os
import shlex
import stat
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Mapping

from .json_utils import strict_json_loads as _strict_json_loads

WORKSPACE_CONFIG = ".claude-obsidian.json"
VAULT_SCHEMA = "claude-obsidian.workspace.v1"
MAX_WORKSPACE_CONFIG_BYTES = 64 * 1024
MAX_CONFIGURED_PATH_BYTES = 4096
MAX_SHOWN_PATH_CHARACTERS = 300
SHOWN_PATH_END = 256  # "/" and the longest name a file can have
# The longest path that the tools themselves need below a vault.
LONGEST_RUNTIME_PATH = f".vault-meta/transactions/{'x' * 128}/checkpoint.pending.json"


def _is_shown(character: str) -> bool:
    """Not a line break, terminal code, direction mark or other hidden character.

    Python calls some characters of ordinary names unprintable: every space but
    the ASCII one, and the two joiners of Persian, Indic scripts and emoji.
    """

    return (
        character.isprintable()
        or character in "\u200c\u200d"
        or unicodedata.category(character) == "Zs"
    )


def _printable(text: str) -> str:
    """Escape line breaks, terminal codes and hidden characters."""

    return "".join(
        character if _is_shown(character) else character.encode("unicode_escape").decode("ascii")
        for character in text
    )


def shown_path(path: Path | str) -> str:
    """One path for a message, on one line, its middle cut when it is very long.

    A project config names some of these paths, and a stranger may have written it.
    The end stays, because it names the note.
    """

    text = str(path)
    if len(text) <= MAX_SHOWN_PATH_CHARACTERS:
        return _printable(text)
    return (
        f"{_printable(text[:40])}... [middle cut, {len(text)} characters in total] "
        f"...{_printable(text[-SHOWN_PATH_END:])}"
    )


def vault_option(path: Path) -> str:
    """``--vault PATH`` for a command to copy: the whole path, on one line.

    Hidden characters are written as octal bytes in ``$'...'``, which bash and zsh
    turn back into the real name.
    """

    text = str(path)
    if all(map(_is_shown, text)):
        return f"--vault {shlex.quote(text)}"
    quoted = "".join(
        f"\\{character}" if character in "\\'"
        else character if _is_shown(character)
        else "".join(f"\\{byte:03o}" for byte in os.fsencode(character))
        for character in text
    )
    return f"--vault $'{quoted}'"


@contextlib.contextmanager
def short_system_errors() -> Iterator[None]:
    """End a script as the core ends: ``ERR OS`` and exit 2, not a traceback.

    Path.exists(), is_file() and the like raise before Python 3.14 when the system
    calls a path too long, and the traceback shows that path at full length.
    """

    try:
        yield
    except OSError as exc:
        print(f"ERR OS: {shown_path(str(exc))}", file=sys.stderr)
        raise SystemExit(2) from None


class VaultSelectionError(RuntimeError):
    """Raised when a mutable command cannot select one safe vault root."""

    def __init__(self, code: str, message: str):
        super().__init__(_printable(message))
        self.code = code


@dataclass(frozen=True)
class VaultSelection:
    root: Path
    source: str
    legacy: bool = False
    config: Path | None = None

    @property
    def outside_workspace(self) -> bool:
        """True when a project config points beyond the folder that holds it.

        Both paths are already resolved, so a link inside the project that
        leads elsewhere counts as outside.
        """

        return (
            self.source == "workspace-config"
            and self.config is not None
            and self.root != self.config.parent
            and not is_relative_to(self.root, self.config.parent)
        )


def core_command(*arguments: str) -> str:
    """Return a copyable command line for the core; no launcher is installed."""

    script = Path(__file__).resolve().parent.parent / "scripts" / "claude-obsidian.py"
    return shlex.join(["python3", str(script), *arguments])


def selection_fields(selection: VaultSelection) -> dict[str, str]:
    """Name the vault, and how it was chosen, for a plan a person reviews."""

    fields = {
        "vault_root": str(selection.root),
        "selection_source": selection.source,
    }
    if selection.config is not None:
        fields["workspace_config"] = str(selection.config)
    return fields


def _outside_workspace_message(selection: VaultSelection) -> str:
    choice = (
        vault_option(selection.root)
        if len(str(selection.root)) <= MAX_SHOWN_PATH_CHARACTERS
        else "--vault and the folder that the user names"
    )
    return (
        f"{shown_path(selection.config or Path())} selects a vault outside its own project "
        f"folder: {shown_path(selection.root)}. A project config may not choose it, not even "
        "for reading, because a downloaded project could name your private notes. Only the user can "
        "decide this: set CLAUDE_OBSIDIAN_VAULT for good, or repeat the command with "
        f"{choice}"
    )


def assert_write_selection(selection: VaultSelection) -> VaultSelection:
    """Refuse a vault that was chosen by a config pointing elsewhere.

    A downloaded project can carry a config, so only ``--vault`` or
    ``CLAUDE_OBSIDIAN_VAULT`` may choose a vault outside that project.
    ``resolve_vault_root`` calls this for every command, reads included; writing
    commands call it again, so that a later exception for reads cannot reach them.
    """

    if selection.outside_workspace:
        raise VaultSelectionError(
            "VAULT_OUTSIDE_WORKSPACE", _outside_workspace_message(selection)
        )
    return selection


def canonical(path: str | os.PathLike[str] | Path) -> Path:
    return Path(path).expanduser().resolve(strict=False)


def is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _portable_path_key(path: Path) -> str:
    """Return the case/normalization-insensitive identity used by policy."""

    return unicodedata.normalize("NFC", os.fspath(path).replace("\\", "/").casefold())


def supports_confined_dirfd() -> bool:
    """True when the POSIX openat-style confinement primitives all exist.

    Native Windows lacks ``O_DIRECTORY`` and dir_fd support entirely; callers
    take a path-based degraded branch there instead of descriptor confinement.
    ``legacy_lock._supports_confined_runtime`` and the inline probe in
    ``hook_adapter`` intentionally require different primitive sets and stay
    separate.
    """

    return (
        os.name != "nt"
        and hasattr(os, "O_DIRECTORY")
        and os.open in os.supports_dir_fd
        and os.mkdir in os.supports_dir_fd
        and os.rename in os.supports_dir_fd
        and os.stat in os.supports_dir_fd
        and os.unlink in os.supports_dir_fd
    )


def directory_open_flags() -> int:
    """Directory-pinning open flags; flags absent on this platform become 0."""

    return (
        os.O_RDONLY
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )


def read_open_flags() -> int:
    """Regular-file read flags.

    ``O_BINARY`` matters: the Windows CRT defaults descriptors to text mode,
    which strips ``\\r\\n`` during reads and silently corrupts content hashes.
    ``O_NONBLOCK`` keeps a FIFO or device planted at a regular-file path from
    blocking the open; every caller ``fstat``-requires a regular file before
    reading, and the flag does not change reads of regular files. Windows has
    no such flag and no FIFO namespace at these paths.
    """

    return (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )


# Name-surrogate reparse tags only: symlinks and junctions/mount points redirect
# the name lookup, while cloud placeholders (OneDrive/Dropbox) and dedup files
# carry FILE_ATTRIBUTE_REPARSE_POINT without aliasing the path, so a blanket
# attribute check would fail-closed every vault stored in a synced folder.
_NAME_SURROGATE_REPARSE_TAGS = frozenset(
    {
        getattr(stat, "IO_REPARSE_TAG_SYMLINK", 0xA000000C),
        getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003),
    }
)


def is_name_surrogate(value: os.stat_result) -> bool:
    """True when the stat result names a path-redirecting object.

    Covers POSIX symlinks plus Windows junctions/mount points, which since
    Python 3.8 lstat as ordinary directories (``S_ISLNK`` is False) but still
    redirect name lookups exactly like a symlink would.
    """

    return (
        stat.S_ISLNK(value.st_mode)
        or getattr(value, "st_reparse_tag", 0) in _NAME_SURROGATE_REPARSE_TAGS
    )


def linked_path_hint(path: str | os.PathLike[str] | Path) -> str | None:
    """Explain the first link in an absolute path for a no-follow refusal.

    Returns None when no component is a link. Otherwise names the link and
    the resolved path a caller can pass instead, since system links such as
    /home on Fedora Atomic or /tmp on macOS are a common, innocent cause.
    """

    path = Path(path)
    cursor = Path(path.anchor)
    for part in path.parts[1:]:
        cursor = cursor / part
        try:
            if is_name_surrogate(cursor.lstat()):
                return (
                    f"{cursor} is a symbolic link or junction and links are not "
                    f"followed; pass the resolved path instead: {os.path.realpath(path)}"
                )
        except OSError:
            return None
    return None


def assert_unaliased_directory(path: str | os.PathLike[str] | Path) -> os.stat_result:
    """lstat ``path`` and fail unless it is a plain, non-redirecting directory.

    This is a point-in-time check, not descriptor pinning: it offers the same
    guarantee level as the documented degraded (non-dirfd) mode.  Raises
    ``OSError(ELOOP)`` for a symlink or a Windows junction/mount point and
    ``OSError(ENOTDIR)`` for anything that is not a directory, mirroring what
    ``O_DIRECTORY | O_NOFOLLOW`` opens produce on POSIX so callers can share
    one error-mapping path.
    """

    value = os.lstat(path)
    if is_name_surrogate(value):
        raise OSError(errno.ELOOP, f"path is a symlink or directory junction: {path}")
    if not stat.S_ISDIR(value.st_mode):
        raise OSError(errno.ENOTDIR, f"not a directory: {path}")
    return value


def is_same_object(left: os.stat_result, right: os.stat_result) -> bool:
    """samestat with a degraded-identity guard.

    A zero inode (FAT/exFAT, some SMB redirectors) means the filesystem does
    not expose stable identity, so equality can never be asserted.
    """

    if left.st_ino == 0 or right.st_ino == 0:
        return False
    return (left.st_dev, left.st_ino) == (right.st_dev, right.st_ino)


def assert_within(
    root: Path,
    candidate: str | os.PathLike[str] | Path,
    *,
    allow_root: bool = False,
) -> Path:
    """Return a canonical candidate or reject a path outside ``root``.

    Existing symlinks are resolved by :meth:`Path.resolve`; non-existing leaf
    paths inherit the canonicalized parent. This makes the check suitable for
    both reads and planned writes.
    """

    root = canonical(root)
    raw = Path(candidate)
    joined = raw if raw.is_absolute() else root / raw
    resolved = joined.resolve(strict=False)
    if resolved == root and allow_root:
        return resolved
    if resolved == root or not is_relative_to(resolved, root):
        raise VaultSelectionError(
            "PATH_OUTSIDE_VAULT",
            f"path resolves outside the selected vault: {candidate}",
        )
    return resolved


def _read_workspace_config(path: Path) -> Path:
    descriptor = -1
    try:
        before = path.lstat()
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_size > MAX_WORKSPACE_CONFIG_BYTES
        ):
            raise ValueError(
                f"workspace config must be a regular file of at most "
                f"{MAX_WORKSPACE_CONFIG_BYTES} bytes"
            )
        descriptor = os.open(path, read_open_flags())
        opened = os.fstat(descriptor)
        if (
            not stat.S_ISREG(opened.st_mode)
            or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)
            or opened.st_size > MAX_WORKSPACE_CONFIG_BYTES
        ):
            raise ValueError("workspace config changed before it could be read")
        raw = os.read(descriptor, MAX_WORKSPACE_CONFIG_BYTES + 1)
        if len(raw) > MAX_WORKSPACE_CONFIG_BYTES or os.read(descriptor, 1):
            raise ValueError("workspace config exceeds its read limit")
        after = os.fstat(descriptor)
        stable = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_mode")
        if any(getattr(opened, field) != getattr(after, field) for field in stable):
            raise ValueError("workspace config changed while it was read")
        data = _strict_json_loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise VaultSelectionError(
            "INVALID_WORKSPACE_CONFIG", f"cannot read {shown_path(path)}: {shown_path(str(exc))}"
        ) from exc
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    if not isinstance(data, dict):
        raise VaultSelectionError(
            "INVALID_WORKSPACE_CONFIG", f"{shown_path(path)} root must be a JSON object"
        )
    if data.get("schema") != VAULT_SCHEMA:
        raise VaultSelectionError(
            "INVALID_WORKSPACE_CONFIG",
            f"{shown_path(path)} must declare schema={VAULT_SCHEMA!r}",
        )
    configured = data.get("vault")
    if not isinstance(configured, str) or not configured.strip():
        raise VaultSelectionError(
            "INVALID_WORKSPACE_CONFIG", f"{shown_path(path)} has no non-empty 'vault' value"
        )
    try:
        if len(configured.encode("utf-8", "surrogatepass")) > MAX_CONFIGURED_PATH_BYTES:
            raise ValueError(f"it is longer than {MAX_CONFIGURED_PATH_BYTES} bytes")
        if any(unicodedata.category(character) in {"Cc", "Zl", "Zp"} for character in configured):
            raise ValueError("it holds a line break or another control character")
        candidate = Path(configured).expanduser()
        if not candidate.is_absolute():
            candidate = path.parent / candidate
        return canonical(candidate)
    except (OSError, RuntimeError, ValueError) as exc:
        # An unknown user after "~", or a character no path may hold.
        raise VaultSelectionError(
            "INVALID_WORKSPACE_CONFIG",
            f"{shown_path(path)} has an unusable 'vault' value: {shown_path(str(exc))}",
        ) from exc


def _find_workspace_config(start: Path) -> tuple[Path, Path] | None:
    current = canonical(start)
    if current.is_file():
        current = current.parent
    for directory in (current, *current.parents):
        config = directory / WORKSPACE_CONFIG
        try:
            config.lstat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise VaultSelectionError(
                "INVALID_WORKSPACE_CONFIG", f"cannot inspect {shown_path(config)}: {shown_path(str(exc))}"
            ) from exc
        return config, _read_workspace_config(config)
    return None


def is_initialized_vault(path: Path) -> bool:
    path = canonical(path)
    return (path / "wiki").is_dir() and (
        (path / ".obsidian").is_dir() or (path / ".raw").is_dir()
    )


def is_adoptable_vault(path: Path) -> bool:
    path = canonical(path)
    return path.is_dir() and (
        (path / ".obsidian").is_dir()
        or (path / "wiki").is_dir()
        or (path / WORKSPACE_CONFIG).is_file()
    )


def _nearest_vault(start: Path) -> Path | None:
    current = canonical(start)
    if current.is_file():
        current = current.parent
    for directory in (current, *current.parents):
        if is_initialized_vault(directory):
            return directory
    return None


def _reason(exc: OSError) -> str:
    return exc.strerror or type(exc).__name__


def assert_vault_path_fits(root: Path) -> None:
    """Refuse a root that leaves no room for the files the tools keep in a vault.

    The system counts the whole path of a file: at most 1,023 bytes on macOS and
    4,095 on Linux. A root close to that is found, and then one lookup below it
    fails in the middle of a command. One question here answers for all of them.
    """

    try:
        os.lstat(root / LONGEST_RUNTIME_PATH)
    except OSError as exc:
        if exc.errno == errno.ENAMETOOLONG:
            raise VaultSelectionError(
                "VAULT_UNREADABLE",
                f"cannot use {shown_path(root)} as a vault: {_reason(exc)}, "
                "with the files that belong in it",
            ) from exc


@contextlib.contextmanager
def _refused_when_unreadable() -> Iterator[None]:
    try:
        yield
    except OSError as exc:
        raise VaultSelectionError(
            "VAULT_UNREADABLE",
            f"cannot look for a vault: {_reason(exc)}: {shown_path(exc.filename or 'current folder')}",
        ) from exc


def validate_vault_root(
    root: str | os.PathLike[str] | Path,
    *,
    allow_uninitialized: bool = False,
) -> Path:
    resolved = canonical(root)
    try:
        str(resolved).encode("utf-8")
    except UnicodeEncodeError as exc:
        # Plans, reports and records hold this path as UTF-8 text.
        raise VaultSelectionError(
            "VAULT_PATH_NOT_UTF8", f"vault path is not valid UTF-8: {shown_path(resolved)}"
        ) from exc
    assert_vault_path_fits(resolved)
    try:
        if not resolved.exists():
            if allow_uninitialized:
                parent = resolved.parent
                if not parent.exists() or not parent.is_dir():
                    raise VaultSelectionError(
                        "VAULT_PARENT_MISSING", f"vault parent does not exist: {shown_path(parent)}"
                    )
                return resolved
            raise VaultSelectionError("VAULT_MISSING", f"vault does not exist: {shown_path(resolved)}")
        if not resolved.is_dir():
            raise VaultSelectionError("VAULT_NOT_DIRECTORY", f"not a directory: {shown_path(resolved)}")
        if not allow_uninitialized and not is_adoptable_vault(resolved):
            raise VaultSelectionError(
                "VAULT_SENTINEL_MISSING",
                f"{shown_path(resolved)} is not a claude-obsidian or Obsidian vault",
            )
    except OSError as exc:
        # Python before 3.14 raises here for a path that it may not enter.
        raise VaultSelectionError(
            "VAULT_UNREADABLE",
            f"cannot use {shown_path(resolved)} as a vault: {_reason(exc)}",
        ) from exc
    return resolved


def assert_not_plugin_tree(
    candidate: str | os.PathLike[str] | Path,
    plugin_root: str | os.PathLike[str] | Path,
    *,
    source: str = "explicit",
) -> Path:
    """Reject mutable vault state anywhere inside the installed product tree."""

    resolved = canonical(candidate)
    plugin = canonical(plugin_root)
    resolved_key = _portable_path_key(resolved)
    plugin_key = _portable_path_key(plugin).rstrip("/")
    same_product = resolved_key == plugin_key
    product_descendant = resolved_key.startswith(plugin_key + "/")
    if same_product:
        if source == "cwd-discovery":
            raise VaultSelectionError(
                "PLUGIN_ROOT_IS_NOT_VAULT",
                "implicit discovery selected the plugin installation; pass a user vault with --vault",
            )
        raise VaultSelectionError(
            "PLUGIN_ROOT_IS_NOT_VAULT",
            "refusing to write mutable vault state into the plugin installation",
        )
    if product_descendant:
        raise VaultSelectionError(
            "PLUGIN_TREE_IS_NOT_VAULT",
            "refusing to write mutable vault state into plugin templates, examples, or other product files",
        )
    return resolved


RESERVED_WINDOWS_DEVICE_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        "CONIN$",
        "CONOUT$",
        "CLOCK$",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
        "COM\u00b9",
        "COM\u00b2",
        "COM\u00b3",
        "LPT\u00b9",
        "LPT\u00b2",
        "LPT\u00b3",
    }
)


@_refused_when_unreadable()
def resolve_vault_root(
    explicit: str | os.PathLike[str] | Path | None = None,
    *,
    start: str | os.PathLike[str] | Path | None = None,
    environ: Mapping[str, str] | None = None,
    plugin_root: str | os.PathLike[str] | Path | None = None,
    allow_uninitialized: bool = False,
    allow_plugin_root: bool = False,
    allow_outside_workspace: bool = False,
) -> VaultSelection:
    """Resolve one vault using documented precedence and fail closed.

    Precedence: explicit argument, ``CLAUDE_OBSIDIAN_VAULT``, nearest workspace
    config, then nearest initialized vault from the current working directory.
    The plugin installation root is never accepted by implicit discovery.
    ``allow_outside_workspace`` is for the hooks, which ask for their own consent.
    """

    env = os.environ if environ is None else environ
    cwd = canonical(Path.cwd() if start is None else start)
    plugin = canonical(plugin_root) if plugin_root is not None else None
    source: str
    config: Path | None = None
    if explicit is not None:
        if not os.fspath(explicit).strip():
            raise VaultSelectionError(
                "EMPTY_VAULT_PATH", "--vault is empty; is the variable that names the vault set?"
            )
        candidate = canonical(explicit)
        source = "explicit"
    elif env.get("CLAUDE_OBSIDIAN_VAULT"):
        candidate = canonical(env["CLAUDE_OBSIDIAN_VAULT"])
        source = "environment"
    else:
        configured = _find_workspace_config(cwd)
        if configured is not None:
            config, candidate = configured
            source = "workspace-config"
        else:
            # Product distributions intentionally exclude contributor vault
            # sentinels.  Refuse implicit discovery from the product tree
            # before searching ancestors so source and packaged checkouts have
            # identical, actionable behavior.
            if plugin is not None and not allow_plugin_root:
                assert_not_plugin_tree(cwd, plugin, source="cwd-discovery")
            nearest = _nearest_vault(cwd)
            if nearest is None:
                raise VaultSelectionError(
                    "VAULT_NOT_FOUND",
                    "no vault selected; pass --vault or set CLAUDE_OBSIDIAN_VAULT, "
                    "or create one with: init PATH",
                )
            candidate = nearest
            source = "cwd-discovery"

    if not allow_outside_workspace:
        # First, so that a config cannot be used to ask which folders exist.
        assert_write_selection(VaultSelection(root=candidate, source=source, config=config))
    candidate = validate_vault_root(candidate, allow_uninitialized=allow_uninitialized)
    if plugin is not None and not allow_plugin_root:
        assert_not_plugin_tree(candidate, plugin, source=source)

    legacy = not (candidate / WORKSPACE_CONFIG).is_file()
    return VaultSelection(root=candidate, source=source, legacy=legacy, config=config)
