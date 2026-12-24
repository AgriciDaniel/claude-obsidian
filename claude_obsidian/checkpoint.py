"""Explicit, exact-operation Git checkpoints for completed transactions.

One commit covers one operation, or several that the caller lists together.
Operations that rewrite the same files (every save rewrites the index) can only
be committed together: the first one no longer matches the live files, and the
last one alone would commit an index that links notes Git does not have.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import uuid
from contextvars import ContextVar, Token
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Collection, Mapping, Sequence

from .fs_confined import fsync_directory_fd
from .json_utils import strict_json_loads
from .lint_engine import lint_vault
from .paths import canonical, core_command, directory_open_flags, read_open_flags, shown_path
from .transaction import (
    JOURNAL_SCHEMA,
    MAX_TRANSACTION_FILE_BYTES,
    RESULT_SCHEMA,
    MutationLock,
    TransactionError,
    _safe_hash,
    _safe_vault_path,
    _validate_result_journal_correlation,
    _validated_journal_writes,
    read_vault_regular,
    safe_operation_id,
    sha256_bytes,
)


CHECKPOINT_SCHEMA = "claude-obsidian.checkpoint.v1"
PENDING_SCHEMA = "claude-obsidian.checkpoint-pending.v1"
PENDING_NAME = "checkpoint.pending.json"
FINAL_NAME = "checkpoint.json"
# Present only in the records of a checkpoint that covers several operations.
GROUP_FIELDS = ("operation_ids", "transaction_results_sha256")
MAX_CHECKPOINT_STATE_BYTES = 8 * 1024 * 1024
MAX_CHECKPOINT_MESSAGE_BYTES = 64 * 1024
MAX_CHECKPOINT_RUNTIME_ENTRIES = 4096
MAX_LISTED_OPERATIONS = 50
_GIT_PATH_BATCH = 500

BLOCKING_LINT_CATEGORIES = (
    "dead_links",
    "ambiguous_targets",
    "missing_frontmatter",
    "stale_index_entries",
    "read_errors",
    "configuration_errors",
    "provenance_errors",
)


class CheckpointError(TransactionError):
    exit_code = 4


_ACTIVE_ROOT: ContextVar[tuple[Path, int] | None] = ContextVar(
    "claude_obsidian_checkpoint_root",
    default=None,
)


def _active_root_fd(root: Path) -> int | None:
    active = _ACTIVE_ROOT.get()
    if active is None or active[0] != root:
        return None
    return active[1]


def _descriptor_root_path(root: Path) -> tuple[Path, tuple[int, ...]]:
    """Return a subprocess cwd pinned to the held vault directory."""

    descriptor = _active_root_fd(root)
    if descriptor is None:
        return root, ()
    if sys.platform.startswith("linux"):
        candidate = Path(f"/proc/self/fd/{descriptor}")
    elif sys.platform == "darwin":
        try:
            import fcntl

            resolved = fcntl.fcntl(
                descriptor,
                fcntl.F_GETPATH,
                bytes(1024),
            ).split(b"\0", 1)[0]
        except (AttributeError, OSError) as exc:
            raise CheckpointError(
                "CHECKPOINT_FD_CWD_UNSUPPORTED",
                f"cannot resolve the pinned vault descriptor for Git: {exc}",
            ) from exc
        if not resolved:
            raise CheckpointError(
                "CHECKPOINT_FD_CWD_UNSUPPORTED",
                "cannot resolve the pinned vault descriptor for Git",
            )
        candidate = Path(os.fsdecode(resolved))
    else:
        raise CheckpointError(
            "CHECKPOINT_FD_CWD_UNSUPPORTED",
            "descriptor-anchored Git requires WSL/Linux or macOS",
        )
    probe: int | None = None
    try:
        opened = os.fstat(descriptor)
        flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
        probe = os.open(candidate, flags)
        alias = os.fstat(probe)
    except OSError as exc:
        raise CheckpointError(
            "CHECKPOINT_FD_CWD_UNSUPPORTED",
            f"cannot expose the pinned vault descriptor to Git: {exc}",
        ) from exc
    finally:
        if probe is not None:
            os.close(probe)
    if (
        not stat.S_ISDIR(alias.st_mode)
        or (opened.st_dev, opened.st_ino) != (alias.st_dev, alias.st_ino)
    ):
        raise CheckpointError(
            "CHECKPOINT_FD_CWD_UNSUPPORTED",
            "descriptor Git cwd does not identify the selected vault",
        )
    return candidate, (descriptor,)


def _same_as_active_root(root: Path, candidate: Path) -> bool:
    descriptor = _active_root_fd(root)
    if descriptor is None:
        return canonical(candidate) == root
    try:
        expected = os.fstat(descriptor)
        actual = candidate.stat()
    except OSError:
        return False
    return (expected.st_dev, expected.st_ino) == (actual.st_dev, actual.st_ino)


_SAFE_GIT_CONFIG_FLAGS: tuple[str, ...] = (
    "-c",
    "core.fsmonitor=false",
    "-c",
    f"core.hooksPath={os.devnull}",
    "-c",
    f"core.attributesFile={os.devnull}",
    "-c",
    "diff.external=",
    "-c",
    "core.pager=cat",
)


def _git_environment(
    overrides: Mapping[str, str] | None = None,
    *,
    allow_global_config: bool = False,
) -> dict[str, str]:
    environment = dict(os.environ)
    # The selected vault, not an inherited Git override, defines checkpoint scope.
    exact_overrides = {
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_CEILING_DIRECTORIES",
        "GIT_COMMON_DIR",
        "GIT_CONFIG",
        "GIT_CONFIG_COUNT",
        "GIT_CONFIG_GLOBAL",
        "GIT_CONFIG_NOSYSTEM",
        "GIT_CONFIG_PARAMETERS",
        "GIT_CONFIG_SYSTEM",
        "GIT_DIR",
        "GIT_DISCOVERY_ACROSS_FILESYSTEM",
        "GIT_EXEC_PATH",
        "GIT_EXTERNAL_DIFF",
        "GIT_GRAFT_FILE",
        "GIT_INDEX_FILE",
        "GIT_NAMESPACE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_REPLACE_REF_BASE",
        "GIT_SHALLOW_FILE",
        "GIT_SSH_COMMAND",
        "GIT_WORK_TREE",
    }
    for name in list(environment):
        if name in exact_overrides or name.startswith(
            ("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")
        ):
            environment.pop(name, None)
    environment["GIT_LITERAL_PATHSPECS"] = "1"
    # A checkpoint needs no network. Without these, a missing object in a partial
    # clone is fetched, and the vault's own config names the program that does it.
    environment["GIT_NO_LAZY_FETCH"] = "1"
    environment["GIT_ALLOW_PROTOCOL"] = "none"  # the same, for an older Git
    if not allow_global_config:
        environment["GIT_CONFIG_NOSYSTEM"] = "1"
        environment["GIT_CONFIG_GLOBAL"] = os.devnull
    if overrides:
        environment.update(overrides)
    return environment


def _resolve_commit_identity(root: Path) -> dict[str, str]:
    """Resolve commit author/committer identity without enabling global config for mutating Git calls."""

    def read_config_value(key: str, *, local_only: bool) -> str | None:
        args = ["config", *(["--local"] if local_only else []), "--get", key]
        cwd, pass_fds = _descriptor_root_path(root)
        try:
            completed = subprocess.run(
                ["git", *_SAFE_GIT_CONFIG_FLAGS, *args],
                cwd=cwd,
                pass_fds=pass_fds,
                env=_git_environment(allow_global_config=not local_only),
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )
        except subprocess.TimeoutExpired as exc:
            raise CheckpointError("GIT_FAILED", f"git command timed out: {exc}") from exc
        if completed.returncode == 0:
            value = completed.stdout.strip()
            if value:
                return value
        return None

    author_name = (
        os.environ.get("GIT_AUTHOR_NAME", "").strip()
        or read_config_value("user.name", local_only=True)
        or read_config_value("user.name", local_only=False)
    )
    author_email = (
        os.environ.get("GIT_AUTHOR_EMAIL", "").strip()
        or read_config_value("user.email", local_only=True)
        or read_config_value("user.email", local_only=False)
    )
    committer_name = os.environ.get("GIT_COMMITTER_NAME", "").strip() or author_name
    committer_email = os.environ.get("GIT_COMMITTER_EMAIL", "").strip() or author_email
    if not author_name or not author_email or not committer_name or not committer_email:
        raise CheckpointError(
            "GIT_IDENTITY_MISSING",
            "Git user.name and user.email are required for checkpoints; set them via "
            "`git config --local user.name \"Your Name\"` and `git config --local user.email \"you@example.com\"`",
        )
    return {
        "GIT_AUTHOR_NAME": author_name,
        "GIT_AUTHOR_EMAIL": author_email,
        "GIT_COMMITTER_NAME": committer_name,
        "GIT_COMMITTER_EMAIL": committer_email,
    }


def _git(
    root: Path,
    arguments: Sequence[str],
    *,
    check: bool = True,
    environment: Mapping[str, str] | None = None,
    input_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    cwd, pass_fds = _descriptor_root_path(root)
    try:
        completed = subprocess.run(
            ["git", *_SAFE_GIT_CONFIG_FLAGS, *arguments],
            cwd=cwd,
            pass_fds=pass_fds,
            env=_git_environment(environment),
            input=input_text,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    except subprocess.TimeoutExpired as exc:
        raise CheckpointError("GIT_FAILED", f"git command timed out: {exc}") from exc
    if check and completed.returncode != 0:
        message = (
            completed.stderr.strip() or completed.stdout.strip() or "git command failed"
        )
        raise CheckpointError("GIT_FAILED", message)
    return completed


def _git_bytes(
    root: Path,
    arguments: Sequence[str],
    *,
    check: bool = True,
    environment: Mapping[str, str] | None = None,
    input_bytes: bytes | None = None,
) -> subprocess.CompletedProcess[bytes]:
    cwd, pass_fds = _descriptor_root_path(root)
    try:
        completed = subprocess.run(
            ["git", *_SAFE_GIT_CONFIG_FLAGS, *arguments],
            cwd=cwd,
            pass_fds=pass_fds,
            env=_git_environment(environment),
            stdin=subprocess.DEVNULL if input_bytes is None else None,
            input=input_bytes,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=False,
            check=False,
            timeout=30,
        )
    except subprocess.TimeoutExpired as exc:
        raise CheckpointError("GIT_FAILED", f"git command timed out: {exc}") from exc
    if check and completed.returncode != 0:
        message = (
            completed.stderr.decode("utf-8", errors="replace").strip()
            or completed.stdout.decode("utf-8", errors="replace").strip()
            or "git command failed"
        )
        raise CheckpointError("GIT_FAILED", message)
    return completed


def _oid(value: Any, *, field: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) not in {40, 64}
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise CheckpointError("CORRUPT_CHECKPOINT", f"{field} is not a Git object ID")
    return value


def _document_fingerprint(value: Mapping[str, Any]) -> str:
    return sha256_bytes(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
    )


def _repository_head(root: Path) -> str:
    inside = _git(root, ["rev-parse", "--is-inside-work-tree"], check=False)
    if inside.returncode != 0 or inside.stdout.strip() != "true":
        raise CheckpointError(
            "NOT_A_GIT_REPOSITORY", f"vault is not a Git repository: {shown_path(root)}"
        )
    top = _git(root, ["rev-parse", "--show-toplevel"], check=False)
    if top.returncode != 0 or not _same_as_active_root(root, Path(top.stdout.strip())):
        raise CheckpointError(
            "VAULT_NOT_GIT_ROOT",
            "the selected vault must be the root of its Git repository",
        )
    head = _git(root, ["rev-parse", "--verify", "HEAD^{commit}"], check=False)
    if head.returncode != 0:
        raise CheckpointError(
            "GIT_HEAD_MISSING",
            "the vault repository has no checkpoint parent; create and review an initial "
            "baseline commit before checkpointing an operation",
        )
    return _oid(head.stdout.strip(), field="HEAD")


def _assert_no_git_filters(root: Path) -> None:
    """Refuse a vault whose own Git config names filter commands.

    ``git add`` runs them, and a vault that arrived as an archive or a synced
    folder brings its ``.git/config`` along. Files behind ``include`` count too.
    """

    completed = _git(
        root, ["config", "--name-only", "--get-regexp", r"^filter\."], check=False
    )
    if completed.returncode == 1 and not completed.stdout:
        return
    if completed.returncode != 0:
        raise CheckpointError(
            "GIT_FAILED", completed.stderr.strip() or "cannot read the Git config"
        )
    names = sorted(set(completed.stdout.splitlines()))
    shown = ", ".join(names[:6]) + (" and more" if len(names) > 6 else "")
    raise CheckpointError(
        "GIT_FILTER_CONFIGURED",
        f"the Git config of this vault sets filter commands ({shown}), and Git could "
        "run them on your notes. Nothing was committed. If you know these filters, "
        "commit by hand. If you do not, do not run Git in this vault until you have "
        "removed them from its config",
    )


def _head_ref(root: Path) -> str | None:
    completed = _git(root, ["symbolic-ref", "-q", "HEAD"], check=False)
    if completed.returncode != 0:
        return None
    value = completed.stdout.strip()
    valid = _git(root, ["check-ref-format", value], check=False)
    if not value.startswith("refs/heads/") or valid.returncode != 0:
        raise CheckpointError(
            "UNSAFE_HEAD_REF", f"HEAD uses an unsupported symbolic ref: {value}"
        )
    return value


def _validated_operation_id(value: Any) -> str:
    try:
        operation_id = safe_operation_id(value)
    except TransactionError as exc:
        raise CheckpointError(exc.code, str(exc)) from exc
    if operation_id in {".", ".."}:
        raise CheckpointError(
            "INVALID_OPERATION_ID", "operation_id is not a path component"
        )
    return operation_id


def _strict_json_object(raw: bytes, *, label: str, code: str) -> dict[str, Any]:
    try:
        parsed = strict_json_loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise CheckpointError(code, f"cannot parse {label}: {exc}") from exc
    if not isinstance(parsed, dict):
        raise CheckpointError(code, f"{label} must be a JSON object")
    return parsed


class _CheckpointStore:
    """Pinned transaction/checkpoint state for one held mutation lock."""

    def __init__(self, lock: MutationLock, root: Path, operation_id: str):
        self.lock = lock
        self.root = root
        self.operation_id = operation_id
        self.meta_fd = lock.duplicate_parent_fd()
        self.transactions_fd = -1
        self.operation_fd = -1
        try:
            self.transactions_fd = lock.open_metadata_dir_fd("transactions")
            self.operation_fd = lock.open_metadata_dir_fd(
                f"transactions/{operation_id}"
            )
        except (OSError, TransactionError) as exc:
            self.close()
            cause = exc.__cause__ if isinstance(exc, TransactionError) else exc
            if isinstance(cause, OSError) and cause.errno in {
                errno.ELOOP,
                errno.ENOTDIR,
            }:
                raise CheckpointError(
                    "UNSAFE_TRANSACTION_DIRECTORY",
                    f"transaction directory is not a confined directory: {operation_id}",
                ) from exc
            raise CheckpointError(
                "TRANSACTION_RESULT_MISSING",
                f"cannot find completed transaction {operation_id}: {exc}",
            ) from exc

    @property
    def display_directory(self) -> Path:
        return self.root / ".vault-meta" / "transactions" / self.operation_id

    def close(self) -> None:
        for name in ("operation_fd", "transactions_fd", "meta_fd"):
            descriptor = getattr(self, name, -1)
            if descriptor >= 0:
                os.close(descriptor)
                setattr(self, name, -1)

    def __enter__(self) -> "_CheckpointStore":
        return self

    def __exit__(self, _type: Any, _value: Any, _traceback: Any) -> None:
        self.close()

    def _assert_current(self) -> None:
        self.lock.assert_runtime_namespace_current()
        try:
            transactions = os.stat(
                "transactions", dir_fd=self.meta_fd, follow_symlinks=False
            )
            pinned_transactions = os.fstat(self.transactions_fd)
            operation = os.stat(
                self.operation_id,
                dir_fd=self.transactions_fd,
                follow_symlinks=False,
            )
            pinned_operation = os.fstat(self.operation_fd)
        except OSError as exc:
            raise CheckpointError(
                "RUNTIME_NAMESPACE_CHANGED",
                f"checkpoint runtime namespace changed: {exc}",
            ) from exc
        if (
            not stat.S_ISDIR(transactions.st_mode)
            or not stat.S_ISDIR(operation.st_mode)
            or (transactions.st_dev, transactions.st_ino)
            != (pinned_transactions.st_dev, pinned_transactions.st_ino)
            or (operation.st_dev, operation.st_ino)
            != (pinned_operation.st_dev, pinned_operation.st_ino)
        ):
            raise CheckpointError(
                "RUNTIME_NAMESPACE_CHANGED",
                "checkpoint runtime namespace changed while the lock was held",
            )

    def exists(self, name: str) -> bool:
        try:
            metadata = os.stat(name, dir_fd=self.operation_fd, follow_symlinks=False)
        except FileNotFoundError:
            return False
        except OSError as exc:
            raise CheckpointError(
                "CORRUPT_CHECKPOINT", f"cannot inspect {name}: {exc}"
            ) from exc
        if not stat.S_ISREG(metadata.st_mode):
            raise CheckpointError(
                "CORRUPT_CHECKPOINT", f"checkpoint state is not regular: {name}"
            )
        return True

    def read(self, name: str, *, label: str, code: str) -> dict[str, Any]:
        descriptor = -1
        try:
            before = os.stat(name, dir_fd=self.operation_fd, follow_symlinks=False)
            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_size > MAX_CHECKPOINT_STATE_BYTES
            ):
                raise CheckpointError(code, f"{label} is not a bounded regular file")
            descriptor = os.open(name, read_open_flags(), dir_fd=self.operation_fd)
            opened = os.fstat(descriptor)
            if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
                raise CheckpointError(code, f"{label} changed before it could be read")
            chunks: list[bytes] = []
            remaining = MAX_CHECKPOINT_STATE_BYTES + 1
            while remaining > 0:
                block = os.read(descriptor, min(remaining, 1024 * 1024))
                if not block:
                    break
                chunks.append(block)
                remaining -= len(block)
            raw = b"".join(chunks)
            after = os.fstat(descriptor)
            stable = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_mode")
            if len(raw) > MAX_CHECKPOINT_STATE_BYTES or any(
                getattr(opened, field) != getattr(after, field) for field in stable
            ):
                raise CheckpointError(code, f"{label} changed while it was read")
            return _strict_json_object(raw, label=label, code=code)
        except FileNotFoundError as exc:
            raise CheckpointError(code, f"cannot find {label}") from exc
        except OSError as exc:
            raise CheckpointError(code, f"cannot read {label}: {exc}") from exc
        finally:
            if descriptor >= 0:
                os.close(descriptor)

    def write(self, name: str, value: Mapping[str, Any]) -> None:
        self._assert_current()
        raw = (
            json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        ).encode("utf-8")
        if len(raw) > MAX_CHECKPOINT_STATE_BYTES:
            raise CheckpointError(
                "CHECKPOINT_STATE_TOO_LARGE",
                f"checkpoint state exceeds {MAX_CHECKPOINT_STATE_BYTES} bytes",
            )
        temporary = f".{name}.tmp-{os.getpid()}-{uuid.uuid4().hex}"
        descriptor = -1
        try:
            descriptor = os.open(
                temporary,
                os.O_WRONLY
                | os.O_CREAT
                | os.O_EXCL
                | os.O_NOFOLLOW
                | getattr(os, "O_CLOEXEC", 0),
                0o600,
                dir_fd=self.operation_fd,
            )
            with os.fdopen(descriptor, "wb") as handle:
                descriptor = -1
                handle.write(raw)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(
                temporary,
                name,
                src_dir_fd=self.operation_fd,
                dst_dir_fd=self.operation_fd,
            )
            fsync_directory_fd(self.operation_fd)
            self._assert_current()
        finally:
            if descriptor >= 0:
                os.close(descriptor)
            try:
                os.unlink(temporary, dir_fd=self.operation_fd)
            except FileNotFoundError:
                pass

    def unlink(self, name: str) -> None:
        self._assert_current()
        try:
            os.unlink(name, dir_fd=self.operation_fd)
        except FileNotFoundError:
            return
        except OSError as exc:
            raise CheckpointError(
                "CORRUPT_CHECKPOINT", f"cannot remove {name}: {exc}"
            ) from exc
        fsync_directory_fd(self.operation_fd)
        self._assert_current()

    def operation_names(self) -> list[str]:
        """List operation directories, skipping internal dotfiles."""

        try:
            with os.scandir(self.transactions_fd) as entries:
                names: list[str] = []
                for entry in entries:
                    names.append(entry.name)
                    if len(names) > MAX_CHECKPOINT_RUNTIME_ENTRIES:
                        raise CheckpointError(
                            "CORRUPT_CHECKPOINT",
                            "transaction runtime exceeds the checkpoint entry limit",
                        )
                names.sort()
        except OSError as exc:
            raise CheckpointError(
                "CORRUPT_CHECKPOINT", f"cannot list transaction state: {exc}"
            ) from exc
        return [name for name in names if not name.startswith(".")]

    def other_pending(self, members: Collection[str] = ()) -> str | None:
        """Return an unfinished checkpoint that involves none of ``members``."""

        flags = directory_open_flags()
        for name in self.operation_names():
            if name == self.operation_id or name in members:
                continue
            descriptor = -1
            try:
                descriptor = os.open(name, flags, dir_fd=self.transactions_fd)
                try:
                    pending = os.stat(
                        PENDING_NAME,
                        dir_fd=descriptor,
                        follow_symlinks=False,
                    )
                except FileNotFoundError:
                    continue
                if not stat.S_ISREG(pending.st_mode):
                    raise CheckpointError(
                        "CORRUPT_CHECKPOINT",
                        f"unsafe pending checkpoint state: {name}",
                    )
                # Close power-loss window between writing FINAL_NAME and
                # unlinking PENDING_NAME: only clean up PENDING_NAME after
                # validating FINAL_NAME JSON, schema, operation_id, and commit OID.
                final_present = False
                try:
                    final = os.stat(
                        FINAL_NAME,
                        dir_fd=descriptor,
                        follow_symlinks=False,
                    )
                    final_present = True
                except FileNotFoundError:
                    final = None
                if final_present:
                    if final is None or not stat.S_ISREG(final.st_mode) or final.st_size > MAX_CHECKPOINT_STATE_BYTES:
                        raise CheckpointError(
                            "CORRUPT_CHECKPOINT",
                            f"invalid finalized checkpoint alongside pending marker: {name}",
                        )
                    final_fd = os.open(FINAL_NAME, read_open_flags(), dir_fd=descriptor)
                    try:
                        with os.fdopen(final_fd, "rb") as handle:
                            final_fd = -1
                            raw_final = handle.read(MAX_CHECKPOINT_STATE_BYTES + 1)
                    finally:
                        if final_fd >= 0:
                            os.close(final_fd)
                    if len(raw_final) > MAX_CHECKPOINT_STATE_BYTES:
                        raise CheckpointError(
                            "CORRUPT_CHECKPOINT",
                            f"oversized finalized checkpoint alongside pending marker: {name}",
                        )
                    try:
                        final_doc = strict_json_loads(raw_final.decode("utf-8"))
                    except (UnicodeDecodeError, ValueError) as exc:
                        raise CheckpointError(
                            "CORRUPT_CHECKPOINT",
                            f"corrupt finalized checkpoint alongside pending marker: {name}",
                        ) from exc
                    commit_oid = final_doc.get("commit") if isinstance(final_doc, dict) else None
                    if (
                        not isinstance(final_doc, dict)
                        or final_doc.get("schema") != CHECKPOINT_SCHEMA
                        or final_doc.get("operation_id") != name
                        or not isinstance(commit_oid, str)
                        or len(commit_oid) not in {40, 64}
                        or any(ch not in "0123456789abcdef" for ch in commit_oid)
                    ):
                        raise CheckpointError(
                            "CORRUPT_CHECKPOINT",
                            f"malformed finalized checkpoint alongside pending marker: {name}",
                        )
                    ancestor = _git(
                        self.root,
                        ["merge-base", "--is-ancestor", commit_oid, "HEAD"],
                        check=False,
                    )
                    if ancestor.returncode != 0:
                        raise CheckpointError(
                            "CORRUPT_CHECKPOINT",
                            f"finalized checkpoint commit is not an ancestor of HEAD: {name}",
                        )
                    try:
                        os.unlink(PENDING_NAME, dir_fd=descriptor)
                    except FileNotFoundError:
                        pass
                    else:
                        fsync_directory_fd(descriptor)
                    continue
                return name
            except FileNotFoundError:
                continue
            except OSError as exc:
                raise CheckpointError(
                    "CORRUPT_CHECKPOINT", f"unsafe transaction entry {name}: {exc}"
                ) from exc
            finally:
                if descriptor >= 0:
                    os.close(descriptor)
        return None


def _transaction_result(
    store: _CheckpointStore,
) -> tuple[dict[str, Any], str]:
    result = store.read(
        "changed-paths.json",
        label=f"transaction {store.operation_id} result",
        code="TRANSACTION_RESULT_MISSING",
    )
    if (
        result.get("schema") != RESULT_SCHEMA
        or result.get("operation_id") != store.operation_id
        or result.get("status") != "complete"
        or not isinstance(result.get("changed_paths"), list)
        or not isinstance(result.get("hashes"), dict)
        or not isinstance(result.get("modes"), dict)
    ):
        raise CheckpointError(
            "INVALID_TRANSACTION_RESULT",
            f"transaction result is invalid: {store.operation_id}",
        )
    return result, _document_fingerprint(result)


def _selected_paths(
    vault_root: Path, result: Mapping[str, Any], *, include_raw: bool
) -> tuple[list[str], dict[str, str], dict[str, int]]:
    raw_paths = result["changed_paths"]
    raw_hashes = result["hashes"]
    raw_modes = result["modes"]
    if (
        any(not isinstance(value, str) for value in raw_paths)
        or any(not isinstance(value, str) for value in raw_hashes)
        or any(not isinstance(value, str) for value in raw_modes)
    ):
        raise CheckpointError(
            "INVALID_TRANSACTION_RESULT",
            "transaction paths and hash keys must be strings",
        )
    if set(raw_hashes) != set(raw_paths) or set(raw_modes) != set(raw_paths):
        raise CheckpointError(
            "INVALID_TRANSACTION_RESULT",
            "transaction changed paths, hashes, and modes must have exact coverage",
        )
    selected: list[str] = []
    expected: dict[str, str] = {}
    expected_modes: dict[str, int] = {}
    seen: set[str] = set()
    for value in raw_paths:
        if not isinstance(value, str) or value in seen:
            raise CheckpointError(
                "INVALID_TRANSACTION_RESULT", "transaction paths must be unique strings"
            )
        seen.add(value)
        try:
            relative, _ = _safe_vault_path(vault_root, value)
        except TransactionError as exc:
            raise CheckpointError("INVALID_TRANSACTION_RESULT", str(exc)) from exc
        if relative == ".git" or relative.startswith(".git/"):
            raise CheckpointError(
                "INVALID_TRANSACTION_RESULT",
                "transaction result may not address Git internals",
            )
        digest = raw_hashes.get(relative)
        mode = raw_modes.get(relative)
        if (
            not isinstance(digest, str)
            or len(digest) != 64
            or any(character not in "0123456789abcdef" for character in digest)
        ):
            raise CheckpointError(
                "INVALID_TRANSACTION_RESULT", f"invalid SHA-256 for {relative}"
            )
        if (
            not isinstance(mode, int)
            or isinstance(mode, bool)
            or not 0 <= mode <= 0o777
        ):
            raise CheckpointError(
                "INVALID_TRANSACTION_RESULT", f"invalid file mode for {relative}"
            )
        if (
            relative.startswith(".raw/")
            and relative != ".raw/.manifest.json"
            and not include_raw
        ):
            continue
        selected.append(relative)
        expected[relative] = digest
        expected_modes[relative] = mode
    if not selected:
        raise CheckpointError(
            "NO_CHECKPOINT_PATHS",
            f"transaction has no checkpointable paths: {result['operation_id']}",
        )
    return selected, expected, expected_modes


@dataclass(frozen=True)
class _Record:
    """One completed operation, as its own receipt and journal describe it."""

    operation_id: str
    operation_type: str
    fingerprint: str
    paths: list[str]
    hashes: dict[str, str]
    modes: dict[str, int]
    # None when the journal is missing or unreadable: the order of operations
    # and the state before this one are then unknown.
    originals: dict[str, str | None] | None
    completed: float | None
    checkpointed: bool

    def without(self, ignored: Collection[str]) -> "_Record":
        return replace(self, paths=[path for path in self.paths if path not in ignored])


def _load_record(
    store: _CheckpointStore, *, include_raw: bool, strict: bool
) -> _Record:
    """Read one operation; ``strict`` also requires a journal that matches."""

    result, fingerprint = _transaction_result(store)
    paths, hashes, modes = _selected_paths(store.root, result, include_raw=include_raw)
    originals: dict[str, str | None] | None = None
    completed: float | None = None
    try:
        journal = store.read(
            "journal.json",
            label=f"transaction {store.operation_id} journal",
            code="INVALID_TRANSACTION_RESULT",
        )
        if (
            journal.get("schema") != JOURNAL_SCHEMA
            or journal.get("operation_id") != store.operation_id
            or journal.get("state") not in {"applying", "complete"}
        ):
            raise CheckpointError(
                "INVALID_TRANSACTION_RESULT",
                f"transaction journal is invalid: {store.operation_id}",
            )
        writes = _validated_journal_writes(journal)
        _validate_result_journal_correlation(
            store.operation_id, result, journal, writes
        )
        for field in ("completed_epoch", "created_epoch"):
            value = journal.get(field)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                completed = float(value)
                break
        else:
            raise CheckpointError(
                "INVALID_TRANSACTION_RESULT",
                f"transaction journal has no completion time: {store.operation_id}",
            )
        originals = {write.relative_path: write.original_sha256 for write in writes}
    except TransactionError as exc:
        if strict:
            raise CheckpointError("INVALID_TRANSACTION_RESULT", str(exc)) from exc
    operation_type = result.get("operation_type")
    return _Record(
        operation_id=store.operation_id,
        operation_type=operation_type
        if isinstance(operation_type, str) and operation_type
        else "operation",
        fingerprint=fingerprint,
        paths=paths,
        hashes=hashes,
        modes=modes,
        originals=originals,
        completed=completed,
        checkpointed=store.exists(FINAL_NAME),
    )


def _open_record(lock: MutationLock, root: Path, record: _Record) -> _CheckpointStore:
    """Open one operation of this checkpoint, still as it was verified."""

    member = _CheckpointStore(lock, root, record.operation_id)
    try:
        if _transaction_result(member)[1] != record.fingerprint:
            raise CheckpointError(
                "RUNTIME_NAMESPACE_CHANGED",
                f"transaction {record.operation_id} changed during checkpoint",
            )
    except BaseException:
        member.close()
        raise
    return member


def _member_document(document: Mapping[str, Any], record: _Record) -> dict[str, Any]:
    return {
        **document,
        "operation_id": record.operation_id,
        "transaction_result_sha256": record.fingerprint,
    }


def _clear_pending(store: _CheckpointStore, members: Sequence[_Record]) -> None:
    store.unlink(PENDING_NAME)
    for record in members:
        with _open_record(store.lock, store.root, record) as member:
            member.unlink(PENDING_NAME)


def _recorded_ids(document: Mapping[str, Any], operation_id: str) -> list[str]:
    """Return every operation the pending or final record of one covers."""

    recorded = document.get("operation_ids", [operation_id])
    if (
        not isinstance(recorded, list)
        or operation_id not in recorded
        or any(not isinstance(value, str) for value in recorded)
        or len(set(recorded)) != len(recorded)
    ):
        raise CheckpointError(
            "CORRUPT_CHECKPOINT",
            f"checkpoint record lists invalid operations: {operation_id}",
        )
    return [_validated_operation_id(value) for value in recorded]


def _checkpoint_command(
    root: Path,
    operation_ids: Sequence[str],
    *,
    message: str | None,
    include_raw: bool,
    run_lint: bool,
    lint_as_of: str | None,
) -> str:
    options: list[str] = []
    if message is not None:
        options += ["--message", message]
    if include_raw:
        options.append("--include-raw")
    if not run_lint:
        options.append("--skip-lint")
    elif lint_as_of is not None:
        options += ["--as-of", lint_as_of]
    return core_command("checkpoint", "--vault", str(root), *options, *operation_ids)


def _resume_help(root: Path, document: Mapping[str, Any], operation_id: str) -> str:
    """Name the exact command that finishes a pending checkpoint."""

    ids = _recorded_ids(document, operation_id)
    # The message and the lint date come back from the pending record itself.
    command = _checkpoint_command(
        root,
        ids,
        message=None,
        include_raw=document.get("raw_payloads_included") is True,
        run_lint=document.get("lint_as_of") is not None,
        lint_as_of=None,
    )
    return (
        f"checkpoint {', '.join(ids)} must be resumed before starting another "
        f"checkpoint: {command}"
    )


def _is_superseded(root: Path, pending: Mapping[str, Any]) -> bool:
    """True when a pending commit was never published and no longer can be.

    Its branch moved on without it, or Git already removed the commit. Such a
    record changed nothing in Git, so it counts as no record at all.
    """

    ref = pending.get("head_ref") or "HEAD"
    if (
        pending.get("schema") != PENDING_SCHEMA
        or not isinstance(ref, str)
        or not (ref == "HEAD" or ref.startswith("refs/heads/"))
    ):
        return False
    base = _oid(pending.get("base_commit"), field="base commit")
    commit = _oid(pending.get("commit"), field="checkpoint commit")
    if _git(root, ["cat-file", "-e", commit], check=False).returncode != 0:
        return True
    # Empty when the branch was renamed or deleted; HEAD alone decides then.
    tip = _git(
        root, ["rev-parse", "--verify", "-q", f"{ref}^{{commit}}"], check=False
    ).stdout.strip()
    if tip == base:
        return False
    return not any(
        _is_ancestor(root, commit, value)
        for value in {tip, _repository_head(root)}
        if value
    )


def _drop_superseded(lock: MutationLock, root: Path, requested: Sequence[str]) -> None:
    """Remove superseded pending records that would block this checkpoint.

    The records of the requested operations themselves stay until the new
    pending record replaces them, so an interruption never loses their message.
    """

    with _CheckpointStore(lock, root, requested[0]) as store:
        names = store.operation_names()
    for name in names:
        try:
            with _CheckpointStore(lock, root, name) as store:
                if not store.exists(PENDING_NAME) or store.exists(FINAL_NAME):
                    continue
                document = store.read(
                    PENDING_NAME,
                    label=f"pending checkpoint {name}",
                    code="CORRUPT_CHECKPOINT",
                )
                if set(_recorded_ids(document, name)) != set(
                    requested
                ) and _is_superseded(root, document):
                    store.unlink(PENDING_NAME)
        except CheckpointError:
            # The checks below decide about a record that cannot be read.
            continue


def _recorded_group(
    lock: MutationLock,
    root: Path,
    requested: Sequence[str],
    command: Callable[[Sequence[str]], str],
) -> list[str]:
    """Match the request with a checkpoint its operations already belong to."""

    finished: list[list[str]] = []
    for operation_id in requested:
        with _CheckpointStore(lock, root, operation_id) as store:
            for name in (FINAL_NAME, PENDING_NAME):
                if not store.exists(name):
                    continue
                document = store.read(
                    name,
                    label=f"checkpoint {operation_id} {name}",
                    code="CORRUPT_CHECKPOINT",
                )
                ids = _recorded_ids(document, operation_id)
                if name == FINAL_NAME:
                    finished.append(ids)
                elif set(ids) != set(requested):
                    raise CheckpointError(
                        "PENDING_CHECKPOINT_EXISTS",
                        _resume_help(root, document, operation_id),
                    )
                break
    if not finished:
        return list(requested)
    if all(set(requested) <= set(ids) for ids in finished):
        return finished[0]
    done = {operation_id for ids in finished for operation_id in ids}
    rest = [operation_id for operation_id in requested if operation_id not in done]
    raise CheckpointError(
        "ALREADY_CHECKPOINTED",
        "already checkpointed: "
        + ", ".join(operation_id for operation_id in requested if operation_id in done)
        + (f". Checkpoint the rest: {command(rest)}" if rest else ""),
    )


def _other_records(
    store: _CheckpointStore,
    members: Collection[str],
    *,
    include_raw: bool,
    include_checkpointed: bool = False,
) -> list[_Record]:
    """Read the completed operations outside this checkpoint that can be ordered."""

    records: list[_Record] = []
    for name in store.operation_names():
        if name in members:
            continue
        try:
            with _CheckpointStore(store.lock, store.root, name) as other:
                if not other.exists("changed-paths.json") or (
                    other.exists(FINAL_NAME) and not include_checkpointed
                ):
                    continue
                record = _load_record(other, include_raw=include_raw, strict=True)
        except CheckpointError:
            # Unrelated damage must not block this checkpoint. If it hides an
            # earlier writer, the state check against HEAD reports the gap.
            continue
        records.append(record)
    if records:
        ignored = set(
            _ignored_untracked_paths(
                store.root, sorted({path for item in records for path in item.paths})
            )
        )
        records = [record.without(ignored) for record in records]
    return records


class _VaultState:
    """Compare transaction paths in HEAD with the live files."""

    def __init__(self, root: Path, root_fd: int):
        self.root = root
        self.root_fd = root_fd
        self._entries: dict[str, str | None] = {}
        self._committed: dict[str, str | None] = {}
        self._authored: dict[str, int] = {}

    def load(self, paths: Collection[str]) -> None:
        missing = [path for path in paths if path not in self._entries]
        for start in range(0, len(missing), _GIT_PATH_BATCH):
            batch = missing[start : start + _GIT_PATH_BATCH]
            found = _tree_entries(self.root, "HEAD", batch)
            for path in batch:
                self._entries[path] = found[path][1] if path in found else None

    def committed(self, path: str) -> str | None:
        """SHA-256 of the bytes HEAD holds, or None when HEAD lacks the path."""

        if path not in self._committed:
            self.load([path])
            blob = self._entries[path]
            self._committed[path] = (
                None
                if blob is None
                else sha256_bytes(
                    _git_bytes(self.root, ["cat-file", "blob", blob]).stdout
                )
            )
        return self._committed[path]

    def is_committed(self, path: str) -> bool:
        """True when the live file is exactly what HEAD holds.

        Git's own object ID is computed here, so unchanged files need no Git
        process each.
        """

        self.load([path])
        blob = self._entries[path]
        try:
            live = read_vault_regular(
                self.root, path, limit=MAX_TRANSACTION_FILE_BYTES, root_fd=self.root_fd
            )
        except TransactionError:
            return False
        if live is None or blob is None:
            return live is None and blob is None
        algorithm = "sha1" if len(blob) == 40 else "sha256"
        digest = hashlib.new(algorithm, b"blob %d\0" % len(live), usedforsecurity=False)
        digest.update(live)
        return digest.hexdigest() == blob

    def committed_since(self, path: str, epoch: float) -> bool:
        """True when the version HEAD holds was first committed at or after ``epoch``.

        The author date counts: a rebase or an amend renews only the committer
        date of older content. Git stores whole seconds.
        """

        if path not in self._authored:
            fields = _git(
                self.root, ["rev-list", "-1", "--format=%at", "HEAD", "--", path]
            ).stdout.split()
            known = len(fields) == 3 and fields[2].isdecimal()
            self._authored[path] = int(fields[2]) if known else 0
        return self._authored[path] >= int(epoch)

    def matches(self, path: str, expected: str) -> bool:
        try:
            return _safe_hash(self.root, path, root_fd=self.root_fd) == expected
        except TransactionError:
            return False


def _ordered(records: Collection[_Record]) -> list[_Record]:
    return sorted(records, key=lambda item: (item.completed or 0.0, item.operation_id))


def _writers(records: Sequence[_Record]) -> dict[str, list[_Record]]:
    """Map each path to the ordered records that wrote it."""

    writers: dict[str, list[_Record]] = {}
    for record in records:
        for path in record.paths:
            writers.setdefault(path, []).append(record)
    return writers


def _unseen_in_git(
    record: _Record, writers: Mapping[str, list[_Record]], state: _VaultState
) -> list[str]:
    """List the files of an earlier operation whose result HEAD does not show.

    An operation can be in Git without a checkpoint record, because its files
    were committed by hand, also after further edits. What the live files hold
    now says nothing about that.
    """

    unseen: list[str] = []
    state.load(record.paths)
    for path in record.paths:
        if state.is_committed(path):
            continue
        accepted: set[str | None] = {record.hashes[path]}
        first = writers[path][0] if path in writers else None
        if (
            first is not None
            and first.originals is not None
            and (record.completed or 0.0) < (first.completed or 0.0)
        ):
            accepted.add(first.originals[path])
        held = state.committed(path)
        if held in accepted:
            continue
        # Other bytes are a later edit if they were committed after the
        # operation. The bytes it replaced never count: they were staged before.
        if (
            held is not None
            and held != (record.originals or {}).get(path)
            and state.committed_since(path, record.completed or 0.0)
        ):
            continue
        unseen.append(path)
    return unseen


def _must_join(
    record: _Record, writers: Mapping[str, list[_Record]], state: _VaultState
) -> bool:
    """Decide whether ``record`` has to be in the same commit as ``writers``."""

    shared = [path for path in record.paths if path in writers]
    if not shared:
        return False
    if any(
        (record.completed or 0.0) > (writers[path][-1].completed or 0.0)
        and record.hashes[path] != writers[path][-1].hashes[path]
        for path in shared
    ):
        return True
    if all(
        (record.completed or 0.0) > (writers[path][-1].completed or 0.0)
        for path in shared
    ):
        return False
    return bool(_unseen_in_git(record, writers, state))


def _join_group(
    records: Sequence[_Record], others: Sequence[_Record], state: _VaultState
) -> list[_Record]:
    """Add every operation that has to share this commit, directly or through another."""

    joined = list(records)
    if any(record.completed is None for record in joined):
        return joined
    waiting = list(others)
    while True:
        writers = _writers(joined)
        added = [item for item in waiting if _must_join(item, writers, state)]
        if not added:
            return joined
        joined = _ordered([*joined, *added])
        names = {item.operation_id for item in added}
        waiting = [item for item in waiting if item.operation_id not in names]


def _edited_paths(records: Sequence[_Record], state: _VaultState) -> list[str]:
    return sorted(
        path
        for path, writers in _writers(records).items()
        if not state.matches(path, writers[-1].hashes[path])
    )


def _names(records: Sequence[_Record]) -> str:
    names = [record.operation_id for record in records[:MAX_LISTED_OPERATIONS]]
    if len(records) > len(names):
        names.append(f"and {len(records) - len(names)} more")
    return ", ".join(names)


_COMMIT_BY_HAND = "review git status and commit those files with git yourself"


def _drift_help(
    store: _CheckpointStore,
    records: Sequence[_Record],
    state: _VaultState,
    *,
    include_raw: bool,
    command: Callable[[Sequence[str]], str],
) -> str:
    """Explain drift that a later recorded operation caused; else say nothing."""

    members = {record.operation_id for record in records}
    others = _other_records(
        store, members, include_raw=include_raw, include_checkpointed=True
    )
    joined = _join_group(
        records, [item for item in others if not item.checkpointed], state
    )
    added = [item for item in joined if item.operation_id not in members]
    if added and not _edited_paths(joined, state):
        return (
            f". Not yet checkpointed operations changed the same files: {_names(added)}. "
            f"Checkpoint them together: {command([r.operation_id for r in joined])}"
        )
    writers = _writers(records)
    committed = _ordered(
        [
            item
            for item in others
            if item.checkpointed
            and any(
                path in writers
                and (item.completed or 0.0) > (writers[path][-1].completed or 0.0)
                for path in item.paths
            )
        ]
    )
    if committed and all(record.completed is not None for record in records):
        return (
            ". Later operations that are already checkpointed changed the same "
            f"files: {_names(committed)}. For what is left, {_COMMIT_BY_HAND}"
        )
    return ""


def _require_complete_group(
    store: _CheckpointStore,
    records: Sequence[_Record],
    state: _VaultState,
    *,
    include_raw: bool,
    command: Callable[[Sequence[str]], str],
) -> None:
    """Refuse to commit shared files while an earlier writer is not in Git."""

    members = {record.operation_id for record in records}
    joined = _join_group(
        records, _other_records(store, members, include_raw=include_raw), state
    )
    added = [item for item in joined if item.operation_id not in members]
    if not added:
        return
    edited = _edited_paths(joined, state)
    writers = _writers(records)
    unseen = {path for item in added for path in _unseen_in_git(item, writers, state)}
    raise CheckpointError(
        "EARLIER_OPERATIONS_NOT_CHECKPOINTED",
        f"other operations without a checkpoint changed the same files: "
        f"{_names(added)}. "
        + (
            f"HEAD does not show their result in {', '.join(sorted(unseen))}. "
            if unseen
            else ""
        )
        + f"Committing {_names(records)} alone would split their work. "
        + (
            f"They cannot be checkpointed together, because {', '.join(edited)} "
            f"changed afterwards; {_COMMIT_BY_HAND}"
            if edited
            else "Checkpoint them together: "
            + command([record.operation_id for record in joined])
        ),
    )


def _history_note(records: Sequence[_Record], state: _VaultState) -> str | None:
    """Say which earlier changes no transaction record explains, if any."""

    unknown = [record for record in records if record.originals is None]
    if unknown:
        return (
            f"{_names(unknown)} has no readable journal, so earlier operations "
            "that are not in Git could not be checked. Review git status."
        )
    writers = _writers(records)
    state.load(writers)
    gaps: list[str] = []
    for path, chain in writers.items():
        if state.is_committed(path):
            continue
        # Walk back from the live file to the state HEAD holds. Every step has
        # to start from the bytes that the previous listed operation wrote.
        position = len(chain) - 1
        while position >= 0:
            before = (chain[position].originals or {})[path]
            if before == state.committed(path):
                break
            if position == 0 or before != chain[position - 1].hashes[path]:
                gaps.append(path)
                break
            position -= 1
    if not gaps:
        return None
    return (
        "No transaction record explains an earlier change that this commit "
        f"includes: {', '.join(sorted(gaps))}. Its history was pruned, or the "
        "file was edited outside claude-obsidian, so a related file may still be "
        "missing from Git. Review git status."
    )


def _ignored_untracked_paths(root: Path, paths: Sequence[str]) -> list[str]:
    """Return transaction paths excluded by the vault's reviewed Git policy."""

    if not paths:
        return []
    completed = _git_bytes(
        root,
        ["check-ignore", "-z", "--stdin"],
        check=False,
        # check-ignore's --stdin parser does not support Git's injected
        # :(literal) pathspec form; NUL-delimited stdin is already unambiguous.
        environment={"GIT_LITERAL_PATHSPECS": "0"},
        input_bytes=b"\0".join(os.fsencode(path) for path in paths) + b"\0",
    )
    if completed.returncode not in {0, 1}:
        detail = completed.stderr.decode("utf-8", errors="replace").strip()
        raise CheckpointError(
            "GIT_IGNORE_CHECK_FAILED", detail or "cannot evaluate Git ignore policy"
        )
    return sorted(set(_decode_paths(completed.stdout)))


def _verify_worktree(
    vault_root: Path,
    expected_hashes: Mapping[str, str],
    *,
    root_fd: int | None = None,
) -> None:
    for relative, expected in expected_hashes.items():
        try:
            actual = _safe_hash(vault_root, relative, root_fd=root_fd)
        except TransactionError as exc:
            raise CheckpointError("TRANSACTION_DRIFT", f"{relative}: {exc}") from exc
        if actual != expected:
            raise CheckpointError(
                "TRANSACTION_DRIFT", f"{relative} changed after transaction completion"
            )


def _decode_paths(payload: bytes) -> list[str]:
    return [os.fsdecode(value) for value in payload.split(b"\0") if value]


def _index_tree(
    root: Path,
    *,
    environment: Mapping[str, str] | None = None,
    code: str = "GIT_FAILED",
) -> str:
    completed = _git(root, ["write-tree"], check=False, environment=environment)
    if completed.returncode != 0:
        detail = (
            completed.stderr.strip()
            or completed.stdout.strip()
            or "cannot write Git index tree"
        )
        raise CheckpointError(code, detail)
    return _oid(completed.stdout.strip(), field="index tree")


def _staged_paths(root: Path) -> list[str]:
    completed = _git_bytes(
        root, ["diff", "--cached", "--name-only", "-z", "--"], check=False
    )
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", errors="replace").strip()
        raise CheckpointError(
            "UNRELATED_STAGED_CHANGES", detail or "cannot inspect Git index"
        )
    return sorted(set(_decode_paths(completed.stdout)))


def _intent_to_add_paths(root: Path) -> list[str]:
    """Return index-only paths hidden from the normal cached diff."""

    index = _git_bytes(root, ["ls-files", "--stage", "-z"]).stdout
    index_paths: set[str] = set()
    for record in index.split(b"\0"):
        if not record:
            continue
        try:
            _, raw_path = record.split(b"\t", 1)
        except ValueError as exc:
            raise CheckpointError(
                "UNRELATED_STAGED_CHANGES", "cannot parse Git index entries"
            ) from exc
        index_paths.add(os.fsdecode(raw_path))
    head_paths = set(
        _decode_paths(
            _git_bytes(root, ["ls-tree", "-r", "--name-only", "-z", "HEAD"]).stdout
        )
    )
    staged = set(_staged_paths(root))
    return sorted(index_paths.difference(head_paths, staged))


def _assert_index_clean(root: Path, base_tree: str) -> None:
    staged = _staged_paths(root)
    intent_to_add = _intent_to_add_paths(root)
    index_tree = _index_tree(root, code="UNRELATED_STAGED_CHANGES")
    if staged or intent_to_add or index_tree != base_tree:
        visible = staged + [f"{path} (intent-to-add)" for path in intent_to_add]
        detail = ", ".join(visible) if visible else "index differs from HEAD"
        raise CheckpointError(
            "UNRELATED_STAGED_CHANGES",
            "refusing checkpoint while the Git index already has staged state: "
            + detail,
        )


def _tree_entries(
    root: Path, tree: str, paths: Sequence[str]
) -> dict[str, tuple[str, str]]:
    completed = _git_bytes(
        root, ["ls-tree", "-r", "-z", "--full-tree", tree, "--", *paths]
    )
    entries: dict[str, tuple[str, str]] = {}
    for record in completed.stdout.split(b"\0"):
        if not record:
            continue
        try:
            header, raw_path = record.split(b"\t", 1)
            mode, kind, object_id = header.decode("ascii").split(" ")
        except (ValueError, UnicodeDecodeError) as exc:
            raise CheckpointError(
                "INVALID_GIT_TREE", "Git returned an invalid tree entry"
            ) from exc
        relative = os.fsdecode(raw_path)
        if kind != "blob" or relative in entries:
            raise CheckpointError(
                "INVALID_GIT_TREE", f"unexpected Git entry for {relative}"
            )
        entries[relative] = (mode, _oid(object_id, field=f"blob for {relative}"))
    return entries


def _tree_diff_paths(root: Path, base: str, tree: str) -> set[str]:
    completed = _git_bytes(
        root,
        ["diff-tree", "--no-commit-id", "--name-only", "-r", "-z", base, tree, "--"],
    )
    return set(_decode_paths(completed.stdout))


def _filemode_is_tracked(root: Path) -> bool:
    """Return false only when Git explicitly disables file mode tracking."""

    completed = _git(
        root, ["config", "--bool", "--get", "core.filemode"], check=False
    )
    value = completed.stdout.strip().lower()
    if completed.returncode == 1 and not value:
        return True
    if completed.returncode != 0 or value not in {"true", "false"}:
        detail = completed.stderr.strip() or value or "cannot read core.filemode"
        raise CheckpointError("GIT_FAILED", detail)
    return value == "true"


def _verify_tree(
    root: Path,
    *,
    base: str,
    tree: str,
    paths: Sequence[str],
    expected_hashes: Mapping[str, str],
    expected_modes: Mapping[str, int],
) -> None:
    entries = _tree_entries(root, tree, paths)
    if set(entries) != set(paths):
        missing = sorted(set(paths) - set(entries))
        raise CheckpointError(
            "COMMITTED_CONTENT_MISMATCH",
            "candidate tree is missing transaction paths: " + ", ".join(missing),
        )
    check_modes = _filemode_is_tracked(root)
    for relative in paths:
        if check_modes:
            expected_git_mode = (
                "100755" if expected_modes[relative] & 0o111 else "100644"
            )
            if entries[relative][0] != expected_git_mode:
                raise CheckpointError(
                    "COMMITTED_MODE_MISMATCH",
                    f"Git mode differs from the transaction result for {relative}",
                )
        blob = _git_bytes(root, ["cat-file", "blob", entries[relative][1]]).stdout
        if hashlib.sha256(blob).hexdigest() != expected_hashes[relative]:
            raise CheckpointError(
                "COMMITTED_CONTENT_MISMATCH",
                f"Git blob bytes differ from the transaction result for {relative}",
            )
    changed = _tree_diff_paths(root, base, tree)
    if not changed:
        raise CheckpointError(
            "NOTHING_TO_COMMIT", "transaction paths have no Git changes"
        )
    unexpected = changed.difference(paths)
    if unexpected:
        raise CheckpointError(
            "UNRELATED_TREE_CHANGES",
            "candidate checkpoint contains unrelated paths: "
            + ", ".join(sorted(unexpected)),
        )


def _commit_metadata(root: Path, commit: str) -> tuple[str, str]:
    line = (
        _git(root, ["rev-list", "--parents", "-n", "1", commit]).stdout.strip().split()
    )
    if len(line) != 2 or line[0] != commit:
        raise CheckpointError(
            "CORRUPT_CHECKPOINT", "checkpoint must be a single-parent commit"
        )
    parent = _oid(line[1], field="checkpoint parent")
    tree = _oid(
        _git(root, ["rev-parse", "--verify", f"{commit}^{{tree}}"]).stdout.strip(),
        field="checkpoint tree",
    )
    return parent, tree


def _verify_commit(
    root: Path,
    *,
    commit: str,
    parent: str,
    tree: str,
    paths: Sequence[str],
    expected_hashes: Mapping[str, str],
    expected_modes: Mapping[str, int],
) -> None:
    actual_parent, actual_tree = _commit_metadata(root, commit)
    if actual_parent != parent or actual_tree != tree:
        raise CheckpointError(
            "CORRUPT_CHECKPOINT", "checkpoint commit does not match its pending record"
        )
    _verify_tree(
        root,
        base=parent,
        tree=tree,
        paths=paths,
        expected_hashes=expected_hashes,
        expected_modes=expected_modes,
    )


def _build_pending(
    root: Path,
    *,
    operation_id: str,
    result_fingerprint: str,
    paths: Sequence[str],
    expected_hashes: Mapping[str, str],
    expected_modes: Mapping[str, int],
    ignored_paths: Sequence[str],
    lint_as_of: str | None,
    include_raw: bool,
    commit_message: str,
    group: Mapping[str, Any],
    history_note: str | None,
) -> dict[str, Any]:
    parent = _repository_head(root)
    head_ref = _head_ref(root)
    base_tree = _oid(
        _git(root, ["rev-parse", "--verify", f"{parent}^{{tree}}"]).stdout.strip(),
        field="base tree",
    )
    _assert_index_clean(root, base_tree)

    with tempfile.TemporaryDirectory(prefix="claude-obsidian-checkpoint-") as temporary:
        index = Path(temporary) / "index"
        environment = {"GIT_INDEX_FILE": str(index)}
        _git(root, ["read-tree", parent], environment=environment)
        _git(root, ["add", "--", *paths], environment=environment)
        tree = _index_tree(root, environment=environment)
        _verify_tree(
            root,
            base=parent,
            tree=tree,
            paths=paths,
            expected_hashes=expected_hashes,
            expected_modes=expected_modes,
        )
        identity_env = _resolve_commit_identity(root)
        created = _git(
            root,
            ["commit-tree", tree, "-p", parent, "-F", "-"],
            environment=identity_env,
            input_text=commit_message.rstrip("\n") + "\n",
        )
        commit = _oid(created.stdout.strip(), field="checkpoint commit")
        _verify_commit(
            root,
            commit=commit,
            parent=parent,
            tree=tree,
            paths=paths,
            expected_hashes=expected_hashes,
            expected_modes=expected_modes,
        )

    # Ref and real-index state must still be the exact state that was reviewed.
    if _repository_head(root) != parent or _head_ref(root) != head_ref:
        raise CheckpointError(
            "HEAD_CHANGED_DURING_CHECKPOINT", "Git HEAD changed during checkpoint"
        )
    _assert_index_clean(root, base_tree)
    return {
        "schema": PENDING_SCHEMA,
        "operation_id": operation_id,
        "transaction_result_sha256": result_fingerprint,
        "base_commit": parent,
        "base_tree": base_tree,
        "head_ref": head_ref,
        "target_tree": tree,
        "commit": commit,
        "paths": list(paths),
        "hashes": dict(expected_hashes),
        "modes": dict(expected_modes),
        "ignored_paths": list(ignored_paths),
        "lint_as_of": lint_as_of,
        "raw_payloads_included": include_raw,
        "message": commit_message,
        **group,
        **({"history_note": history_note} if history_note else {}),
    }


def _validate_pending(
    root: Path,
    pending: Mapping[str, Any],
    *,
    operation_id: str,
    result_fingerprint: str,
    paths: Sequence[str],
    expected_hashes: Mapping[str, str],
    expected_modes: Mapping[str, int],
    ignored_paths: Sequence[str],
    lint_as_of: str | None,
    include_raw: bool,
    commit_message: str,
    group: Mapping[str, Any],
) -> dict[str, Any]:
    if (
        pending.get("schema") != PENDING_SCHEMA
        or pending.get("operation_id") != operation_id
        or pending.get("transaction_result_sha256") != result_fingerprint
        or pending.get("paths") != list(paths)
        or pending.get("hashes") != dict(expected_hashes)
        or pending.get("modes") != dict(expected_modes)
        or pending.get("ignored_paths") != list(ignored_paths)
        or pending.get("lint_as_of") != lint_as_of
        or pending.get("raw_payloads_included") is not include_raw
        or pending.get("message") != commit_message
        or any(pending.get(field) != group.get(field) for field in GROUP_FIELDS)
    ):
        raise CheckpointError(
            "PENDING_CHECKPOINT_MISMATCH",
            "pending checkpoint does not match the transaction result and requested options",
        )
    head_ref = pending.get("head_ref")
    if head_ref is not None:
        if not isinstance(head_ref, str) or not head_ref.startswith("refs/heads/"):
            raise CheckpointError(
                "CORRUPT_CHECKPOINT", "pending checkpoint has an unsafe ref"
            )
        if _git(root, ["check-ref-format", head_ref], check=False).returncode != 0:
            raise CheckpointError(
                "CORRUPT_CHECKPOINT", "pending checkpoint has an invalid ref"
            )
    validated = dict(pending)
    validated["base_commit"] = _oid(pending.get("base_commit"), field="base commit")
    validated["base_tree"] = _oid(pending.get("base_tree"), field="base tree")
    validated["target_tree"] = _oid(pending.get("target_tree"), field="target tree")
    validated["commit"] = _oid(pending.get("commit"), field="checkpoint commit")
    actual_base_tree = _oid(
        _git(
            root,
            ["rev-parse", "--verify", f"{validated['base_commit']}^{{tree}}"],
        ).stdout.strip(),
        field="base tree",
    )
    if actual_base_tree != validated["base_tree"]:
        raise CheckpointError("CORRUPT_CHECKPOINT", "pending base tree is invalid")
    _verify_commit(
        root,
        commit=validated["commit"],
        parent=validated["base_commit"],
        tree=validated["target_tree"],
        paths=paths,
        expected_hashes=expected_hashes,
        expected_modes=expected_modes,
    )
    return validated


def _ref_value(root: Path, ref: str) -> str:
    completed = _git(root, ["rev-parse", "--verify", f"{ref}^{{commit}}"], check=False)
    if completed.returncode != 0:
        raise CheckpointError(
            "CHECKPOINT_REF_CHANGED", f"checkpoint ref is missing: {ref}"
        )
    return _oid(completed.stdout.strip(), field=f"ref {ref}")


def _is_ancestor(root: Path, ancestor: str, descendant: str) -> bool:
    completed = _git(
        root, ["merge-base", "--is-ancestor", ancestor, descendant], check=False
    )
    if completed.returncode not in {0, 1}:
        detail = completed.stderr.strip() or "cannot compare checkpoint history"
        raise CheckpointError("GIT_FAILED", detail)
    return completed.returncode == 0


def _final_payload(pending: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "schema": CHECKPOINT_SCHEMA,
        "operation_id": pending["operation_id"],
        "commit": pending["commit"],
        "parent": pending["base_commit"],
        "tree": pending["target_tree"],
        "paths": list(pending["paths"]),
        "ignored_paths": list(pending["ignored_paths"]),
        "lint_as_of": pending["lint_as_of"],
        "raw_payloads_included": pending["raw_payloads_included"],
        "transaction_result_sha256": pending["transaction_result_sha256"],
        **{
            field: pending[field]
            for field in (*GROUP_FIELDS, "history_note")
            if field in pending
        },
    }


def _resume_pending(
    root: Path,
    store: _CheckpointStore,
    pending: Mapping[str, Any],
    members: Sequence[_Record],
) -> dict[str, Any]:
    # The last operation holds the authoritative marker. Mark the others before
    # the ref moves, so pruning cannot drop one of them mid-checkpoint.
    for record in members:
        with _open_record(store.lock, root, record) as member:
            member.write(PENDING_NAME, _member_document(pending, record))
    base = pending["base_commit"]
    commit = pending["commit"]
    target_tree = pending["target_tree"]
    symbolic_ref = pending["head_ref"]
    target_ref = symbolic_ref or "HEAD"
    ref_value = _ref_value(root, target_ref)

    if ref_value == base:
        if _head_ref(root) != symbolic_ref:
            raise CheckpointError(
                "CHECKPOINT_REF_CHANGED",
                "HEAD no longer names the pending checkpoint ref",
            )
        _assert_index_clean(root, pending["base_tree"])
        updated = _git(
            root,
            ["update-ref", target_ref, commit, base],
            check=False,
        )
        if updated.returncode != 0 and _ref_value(root, target_ref) != commit:
            detail = updated.stderr.strip() or "Git ref changed during checkpoint"
            raise CheckpointError("CHECKPOINT_REF_CHANGED", detail)
        ref_value = _ref_value(root, target_ref)

    if ref_value != commit and not _is_ancestor(root, commit, ref_value):
        raise CheckpointError(
            "CHECKPOINT_REF_CHANGED",
            "pending checkpoint ref diverged before finalization",
        )

    # Synchronize the real index only when it is in one of our known states.
    current_head = _repository_head(root)
    if current_head == commit and _head_ref(root) == symbolic_ref:
        index_tree = _index_tree(root, code="CHECKPOINT_INDEX_CHANGED")
        if index_tree == pending["base_tree"]:
            _git(root, ["read-tree", target_tree])
            index_tree = _index_tree(root, code="CHECKPOINT_INDEX_CHANGED")
        if index_tree != target_tree:
            raise CheckpointError(
                "CHECKPOINT_INDEX_CHANGED",
                "Git index changed during checkpoint; pending state was preserved",
            )

    checkpoint = _final_payload(pending)
    # A final record on the last operation means every other one has its own.
    for record in members:
        with _open_record(store.lock, root, record) as member:
            member.write(FINAL_NAME, _member_document(checkpoint, record))
    store.write(FINAL_NAME, checkpoint)
    _clear_pending(store, members)
    return checkpoint


def _existing_checkpoint(
    root: Path,
    store: _CheckpointStore,
    *,
    operation_id: str,
    result_fingerprint: str,
    paths: Sequence[str],
    expected_hashes: Mapping[str, str],
    expected_modes: Mapping[str, int],
    ignored_paths: Sequence[str],
    lint_as_of: str | None,
    include_raw: bool,
    group: Mapping[str, Any],
) -> dict[str, Any] | None:
    if not store.exists(FINAL_NAME):
        return None
    checkpoint = store.read(
        FINAL_NAME,
        label=f"checkpoint {operation_id}",
        code="CORRUPT_CHECKPOINT",
    )
    if (
        checkpoint.get("schema") != CHECKPOINT_SCHEMA
        or checkpoint.get("operation_id") != operation_id
        or checkpoint.get("paths") != list(paths)
        or checkpoint.get("ignored_paths") != list(ignored_paths)
        or checkpoint.get("lint_as_of") != lint_as_of
        or checkpoint.get("raw_payloads_included") is not include_raw
        or checkpoint.get("transaction_result_sha256") != result_fingerprint
        or any(checkpoint.get(field) != group.get(field) for field in GROUP_FIELDS)
    ):
        raise CheckpointError(
            "CORRUPT_CHECKPOINT", "checkpoint record does not match its transaction"
        )
    commit = _oid(checkpoint.get("commit"), field="checkpoint commit")
    parent, tree = _commit_metadata(root, commit)
    if checkpoint.get("parent") != parent or checkpoint.get("tree") != tree:
        raise CheckpointError(
            "CORRUPT_CHECKPOINT", "checkpoint commit metadata is invalid"
        )
    _verify_tree(
        root,
        base=parent,
        tree=tree,
        paths=paths,
        expected_hashes=expected_hashes,
        expected_modes=expected_modes,
    )
    current = _repository_head(root)
    if current != commit and not _is_ancestor(root, commit, current):
        raise CheckpointError(
            "CHECKPOINT_REF_CHANGED",
            "current HEAD no longer contains the completed checkpoint commit",
        )
    return checkpoint


def _requested_ids(value: str | Sequence[str]) -> list[str]:
    values = [value] if isinstance(value, str) else list(value)
    ids = [_validated_operation_id(item) for item in values]
    if not ids:
        raise CheckpointError("INVALID_OPERATION_ID", "name at least one operation_id")
    if len(set(ids)) != len(ids):
        raise CheckpointError(
            "INVALID_OPERATION_ID", "an operation_id is listed more than once"
        )
    return ids


def _default_message(records: Sequence[_Record]) -> str:
    if len(records) == 1:
        return f"wiki: {records[0].operation_type} {records[0].operation_id}"
    lines = [
        f"- {record.operation_type} {record.operation_id}"
        for record in records[:MAX_LISTED_OPERATIONS]
    ]
    if len(records) > len(lines):
        lines.append(f"- and {len(records) - len(lines)} more")
    return f"wiki: checkpoint {len(records)} operations\n\n" + "\n".join(lines)


def _require_commit_message(message: Any) -> str:
    if not isinstance(message, str) or not message or "\x00" in message:
        raise CheckpointError(
            "INVALID_COMMIT_MESSAGE",
            "commit message must be non-empty text",
        )
    try:
        encoded_message = message.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise CheckpointError(
            "INVALID_COMMIT_MESSAGE",
            "commit message must contain Unicode scalar values only",
        ) from exc
    if len(encoded_message) > MAX_CHECKPOINT_MESSAGE_BYTES:
        raise CheckpointError(
            "INVALID_COMMIT_MESSAGE",
            f"commit message exceeds {MAX_CHECKPOINT_MESSAGE_BYTES} bytes",
        )
    return message


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def _stored_lint_date(store: _CheckpointStore) -> str:
    """Reuse a durable pending or final date; today only for a new checkpoint."""

    for state_name in (FINAL_NAME, PENDING_NAME):
        if not store.exists(state_name):
            continue
        stored = store.read(
            state_name,
            label=f"checkpoint {store.operation_id} {state_name}",
            code="CORRUPT_CHECKPOINT",
        ).get("lint_as_of")
        if isinstance(stored, str):
            try:
                return date.fromisoformat(stored).isoformat()
            except ValueError as exc:
                raise CheckpointError(
                    "CORRUPT_CHECKPOINT",
                    "stored lint_as_of is not an ISO date",
                ) from exc
    return _today()


def _require_clean_lint(root: Path, lint_as_of: str | None) -> None:
    lint_root, _ = _descriptor_root_path(root)
    report = lint_vault(lint_root, as_of=lint_as_of)
    blockers = {
        category: len(report.get(category, []))
        for category in BLOCKING_LINT_CATEGORIES
        if report.get(category)
    }
    if blockers:
        raise CheckpointError(
            "LINT_FAILED",
            "vault lint has blocking findings: "
            + ", ".join(f"{key}={value}" for key, value in sorted(blockers.items())),
        )


def checkpoint_operation(
    vault_root: Path | str,
    operation_id: str | Sequence[str],
    *,
    message: str | None = None,
    include_raw: bool = False,
    run_lint: bool = True,
    as_of: date | str | None = None,
) -> dict[str, Any]:
    """Commit one completed operation, or several listed ones, exactly once."""

    root = canonical(vault_root)
    requested = _requested_ids(operation_id)
    if not run_lint:
        lint_as_of = None
    elif as_of is None:
        # Reuse a durable pending/final date below; choose today only for a
        # brand-new checkpoint.
        lint_as_of = None
    elif isinstance(as_of, datetime):
        raise CheckpointError(
            "INVALID_AS_OF", "as_of must be an ISO date, date object, or null"
        )
    elif isinstance(as_of, date):
        lint_as_of = as_of.isoformat()
    elif isinstance(as_of, str):
        try:
            lint_as_of = date.fromisoformat(as_of).isoformat()
        except ValueError as exc:
            raise CheckpointError(
                "INVALID_AS_OF", "as_of must be ISO YYYY-MM-DD"
            ) from exc
    else:
        raise CheckpointError(
            "INVALID_AS_OF", "as_of must be an ISO date, date object, or null"
        )
    with MutationLock(root) as mutation_lock:
        root_fd = mutation_lock.duplicate_root_fd()
        active_token: Token[tuple[Path, int] | None] = _ACTIVE_ROOT.set((root, root_fd))
        try:
            return _checkpoint_locked(
                mutation_lock,
                root,
                root_fd,
                requested,
                message=message,
                include_raw=include_raw,
                run_lint=run_lint,
                lint_as_of=lint_as_of,
            )
        finally:
            _ACTIVE_ROOT.reset(active_token)
            os.close(root_fd)


def _checkpoint_locked(
    lock: MutationLock,
    root: Path,
    root_fd: int,
    requested: Sequence[str],
    *,
    message: str | None,
    include_raw: bool,
    run_lint: bool,
    lint_as_of: str | None,
) -> dict[str, Any]:
    requested_date = lint_as_of

    def command(operation_ids: Sequence[str]) -> str:
        return _checkpoint_command(
            root,
            operation_ids,
            message=message,
            include_raw=include_raw,
            run_lint=run_lint,
            lint_as_of=requested_date,
        )

    _repository_head(root)
    _assert_no_git_filters(root)
    _drop_superseded(lock, root, requested)
    ids = _recorded_group(lock, root, requested, command)
    records: list[_Record] = []
    for operation_id in ids:
        with _CheckpointStore(lock, root, operation_id) as listed:
            records.append(
                _load_record(listed, include_raw=include_raw, strict=len(ids) > 1)
            )
    records = _ordered(records)
    primary, members = records[-1], records[:-1]
    with _open_record(lock, root, primary) as store:
        pending = (
            store.read(
                PENDING_NAME,
                label=f"pending checkpoint {primary.operation_id}",
                code="CORRUPT_CHECKPOINT",
            )
            if store.exists(PENDING_NAME) and not store.exists(FINAL_NAME)
            else None
        )
        superseded = pending is not None and _is_superseded(root, pending)
        if run_lint and lint_as_of is None:
            lint_as_of = _today() if superseded else _stored_lint_date(store)
        # The last listed operation that wrote a path owns its expected state.
        writers = _writers(records)
        paths = list(writers)
        ignored_paths = _ignored_untracked_paths(root, paths)
        if ignored_paths:
            ignored = set(ignored_paths)
            paths = [path for path in paths if path not in ignored]
        if not paths:
            raise CheckpointError(
                "NO_CHECKPOINT_PATHS",
                "transaction has no checkpointable paths after Git ignore policy: "
                + ", ".join(ignored_paths),
            )
        records = [record.without(ignored_paths) for record in records]
        expected_hashes = {path: writers[path][-1].hashes[path] for path in paths}
        expected_modes = {path: writers[path][-1].modes[path] for path in paths}
        group: dict[str, Any] = (
            {
                "operation_ids": [record.operation_id for record in records],
                "transaction_results_sha256": {
                    record.operation_id: record.fingerprint for record in records
                },
            }
            if members
            else {}
        )
        if message is not None:
            _require_commit_message(message)

        checkpoint = _existing_checkpoint(
            root,
            store,
            operation_id=primary.operation_id,
            result_fingerprint=primary.fingerprint,
            paths=paths,
            expected_hashes=expected_hashes,
            expected_modes=expected_modes,
            ignored_paths=ignored_paths,
            lint_as_of=lint_as_of,
            include_raw=include_raw,
            group=group,
        )
        if checkpoint is not None:
            _clear_pending(store, members)
            return checkpoint

        # Like the lint date, an unstated message comes from the pending record.
        commit_message = _require_commit_message(
            message
            if message is not None
            else pending.get("message")
            if pending is not None
            else _default_message(records)
        )

        if pending is None or superseded:
            other = store.other_pending(ids)
            if other is not None:
                with _CheckpointStore(lock, root, other) as blocked:
                    document = blocked.read(
                        PENDING_NAME,
                        label=f"pending checkpoint {other}",
                        code="CORRUPT_CHECKPOINT",
                    )
                raise CheckpointError(
                    "PENDING_CHECKPOINT_EXISTS", _resume_help(root, document, other)
                )
            state = _VaultState(root, root_fd)
            try:
                _verify_worktree(root, expected_hashes, root_fd=root_fd)
            except CheckpointError as exc:
                raise CheckpointError(
                    exc.code,
                    str(exc)
                    + _drift_help(
                        store, records, state, include_raw=include_raw, command=command
                    ),
                ) from exc
            _require_complete_group(
                store, records, state, include_raw=include_raw, command=command
            )
            history_note = _history_note(records, state)
            if run_lint:
                _require_clean_lint(root, lint_as_of)
            pending = _build_pending(
                root,
                operation_id=primary.operation_id,
                result_fingerprint=primary.fingerprint,
                paths=paths,
                expected_hashes=expected_hashes,
                expected_modes=expected_modes,
                ignored_paths=ignored_paths,
                lint_as_of=lint_as_of,
                include_raw=include_raw,
                commit_message=commit_message,
                group=group,
                history_note=history_note,
            )
            store.write(PENDING_NAME, pending)

        validated = _validate_pending(
            root,
            pending,
            operation_id=primary.operation_id,
            result_fingerprint=primary.fingerprint,
            paths=paths,
            expected_hashes=expected_hashes,
            expected_modes=expected_modes,
            ignored_paths=ignored_paths,
            lint_as_of=lint_as_of,
            include_raw=include_raw,
            commit_message=commit_message,
            group=group,
        )
        return _resume_pending(root, store, validated, members)
