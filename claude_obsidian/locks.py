"""Layer-2 lock liveness, cross-platform boot/namespace identity, and SIGTERM guard."""

from __future__ import annotations

import ctypes
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from functools import lru_cache
from typing import Any, Callable, Iterator, Mapping

from .errors import TerminationRequested

# Verified Linux kernel statfs.f_type magic numbers for local block/memory
# filesystems (explicitly excluding FUSE, 9p/DrvFs, NFS, SMB/CIFS, Ceph, etc.).
_LINUX_LOCAL_FS_MAGICS = frozenset(
    {
        0xEF53,      # ext2 / ext3 / ext4
        0x9123683E,  # btrfs (works on subvolumes where mountinfo dev differs)
        0x58465342,  # xfs
        0x01021994,  # tmpfs
        0x2FC12FC1,  # zfs
        0x794C7630,  # overlayfs
        0xF2F52010,  # f2fs
        0xCA451A4E,  # bcachefs
        0x3153464A,  # jfs
        0x52654973,  # reiserfs
    }
)

_LOCAL_KERNEL_FS_TYPES = frozenset(
    {
        "apfs",
        "bcachefs",
        "btrfs",
        "ext2",
        "ext3",
        "ext4",
        "f2fs",
        "hfs",
        "hfsplus",
        "jfs",
        "overlay",
        "reiserfs",
        "tmpfs",
        "xfs",
        "zfs",
    }
)


def process_alive(pid: int) -> bool | None:
    """Return True if pid is alive, False if absent, None if indeterminate.

    PermissionError (EPERM) is indeterminate rather than alive because a
    different UID or container namespace may own an unrelated process.
    """

    if pid <= 0:
        return False
    if os.name == "nt":
        return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return None
    except OSError:
        return None
    return True


@lru_cache(maxsize=1)
def host_boot_id() -> str | None:
    """Return a per-boot identifier on Linux or macOS, or None if unavailable."""

    if sys.platform.startswith("linux"):
        try:
            with open("/proc/sys/kernel/random/boot_id", "r", encoding="utf-8") as handle:
                value = handle.read().strip()
            return value or None
        except OSError:
            return None
    if sys.platform == "darwin":
        try:
            result = subprocess.run(
                ["sysctl", "-n", "kern.bootsessionuuid"],
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            )
            value = result.stdout.strip()
            return value if result.returncode == 0 and value else None
        except (OSError, subprocess.SubprocessError):
            return None
    return None


@lru_cache(maxsize=1)
def current_pid_namespace() -> str | None:
    """Return the current Linux PID namespace target string, or None."""

    if not sys.platform.startswith("linux"):
        return None
    try:
        return os.readlink("/proc/self/ns/pid")
    except OSError:
        return None


def process_start_ticks(pid: int) -> int | None:
    """Return Linux process start ticks (field 22 of /proc/<pid>/stat) or None."""

    if not sys.platform.startswith("linux") or pid <= 0:
        return None
    try:
        with open(f"/proc/{pid}/stat", "r", encoding="utf-8") as handle:
            raw = handle.read()
    except OSError:
        return None
    rparen = raw.rfind(")")
    if rparen < 0:
        return None
    fields = raw[rparen + 2 :].split()
    # Field 3 is fields[0], so field 22 (starttime) is fields[19].
    if len(fields) <= 19:
        return None
    try:
        return int(fields[19])
    except ValueError:
        return None


def _linux_fstatfs_magic(fd: int) -> int | None:
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        fn = libc.fstatfs
        fn.argtypes = [ctypes.c_int, ctypes.c_void_p]
        fn.restype = ctypes.c_int

        class _LinuxStatFS(ctypes.Structure):
            _fields_ = [("f_type", ctypes.c_ulong), ("_pad", ctypes.c_byte * 256)]

        buf = _LinuxStatFS()
        if fn(int(fd), ctypes.byref(buf)) == 0:
            return int(buf.f_type)
    except (OSError, AttributeError, ValueError):
        return None
    return None


def _darwin_fstatfs_type(fd: int) -> str | None:
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        fn = getattr(libc, "fstatfs$INODE64", None) or getattr(libc, "fstatfs", None)
        if fn is None:
            return None
        fn.argtypes = [ctypes.c_int, ctypes.c_void_p]
        fn.restype = ctypes.c_int
        # macOS struct statfs (64-bit inode ABI): f_fstypename[16] begins at
        # byte offset 72 (bsize:4 + iosize:4 + blocks:8 + bfree:8 + bavail:8 +
        # files:8 + ffree:8 + fsid:8 + owner:4 + type:4 + flags:4 + fssubtype:4).
        buf = ctypes.create_string_buffer(2560)
        if fn(int(fd), buf) == 0:
            raw_name = buf.raw[72:88].split(b"\x00", 1)[0]
            return raw_name.decode("ascii", errors="ignore").lower() or None
    except (OSError, AttributeError, ValueError):
        return None
    return None


def is_local_kernel_filesystem(fd: int) -> bool:
    """Return True only when ``fd`` resides on a verified local kernel filesystem.

    Returns False on 9p/DrvFs, FUSE, NFS, SMB/CIFS, or unknown mounts so
    kernel-local flock is never trusted across cloud-synced or network volumes.
    """

    if sys.platform.startswith("linux"):
        magic = _linux_fstatfs_magic(fd)
        if magic is not None:
            return magic in _LINUX_LOCAL_FS_MAGICS
        try:
            target_dev = os.fstat(fd).st_dev
            major = os.major(target_dev)
            minor = os.minor(target_dev)
            needle = f"{major}:{minor}"
            with open("/proc/self/mountinfo", "r", encoding="utf-8") as handle:
                for line in handle:
                    parts = line.split(" - ", 1)
                    if len(parts) != 2:
                        continue
                    left = parts[0].split()
                    if len(left) >= 3 and left[2] == needle:
                        fs_type = parts[1].split()[0].lower()
                        return fs_type in _LOCAL_KERNEL_FS_TYPES
        except (OSError, ValueError, IndexError):
            return False
        return False
    if sys.platform == "darwin":
        fs_type = _darwin_fstatfs_type(fd)
        return fs_type in {"apfs", "hfs", "hfsplus"}
    return False


def build_lock_owner_metadata(
    *,
    schema: str,
    token: str,
    root_fd: int | None = None,
    flock_held: bool = False,
) -> dict[str, Any]:
    """Build durable lock owner metadata including boot and namespace identity."""

    pid = os.getpid()
    owner: dict[str, Any] = {
        "schema": schema,
        "pid": pid,
        "token": token,
        "host": socket.gethostname(),
        "started_epoch": time.time(),
        "flock_held": bool(flock_held),
    }
    boot = host_boot_id()
    if boot is not None:
        owner["boot_id"] = boot
    pid_ns = current_pid_namespace()
    if pid_ns is not None:
        owner["pid_ns"] = pid_ns
    start_ticks = process_start_ticks(pid)
    if start_ticks is not None:
        owner["pid_start_ticks"] = start_ticks
    if root_fd is not None:
        try:
            st = os.fstat(root_fd)
            owner["root_dev"] = int(st.st_dev)
            owner["root_ino"] = int(st.st_ino)
        except OSError:
            pass
    return owner


def may_reap_lock_owner(
    owner: Mapping[str, Any] | None,
    *,
    now: float,
    lock_fd: int,
    stale_after: float,
    force_stale_lock: bool,
    root_fd: int | None = None,
    caller_holds_flock: bool = False,
    alive_checker: Callable[[int], bool | None] = process_alive,
) -> bool:
    """Decide whether an existing lock directory is provably stale and safe to reap."""

    def _forced_stale_mtime() -> bool:
        if not force_stale_lock:
            return False
        try:
            age = now - os.fstat(lock_fd).st_mtime
        except OSError:
            return False
        return age > stale_after

    if owner is None:
        return _forced_stale_mtime()

    started = owner.get("started_epoch")
    pid = owner.get("pid")
    host = owner.get("host")
    if (
        isinstance(started, bool)
        or not isinstance(started, (int, float))
        or isinstance(pid, bool)
        or not isinstance(pid, int)
    ):
        return _forced_stale_mtime()

    same_host = isinstance(host, str) and host == socket.gethostname()
    owner_boot = owner.get("boot_id") if isinstance(owner.get("boot_id"), str) else None
    my_boot = host_boot_id()
    owner_ns = owner.get("pid_ns") if isinstance(owner.get("pid_ns"), str) else None
    my_ns = current_pid_namespace()

    local_fs = root_fd is not None and is_local_kernel_filesystem(root_fd)
    same_root_inode = False
    if local_fs and root_fd is not None:
        try:
            st = os.fstat(root_fd)
            owner_dev = owner.get("root_dev")
            owner_ino = owner.get("root_ino")
            same_root_inode = (
                owner_dev == int(st.st_dev) and owner_ino == int(st.st_ino)
            )
            boot_inode_match = (
                (owner_dev is None and owner_ino is None) or same_root_inode
            )
        except OSError:
            boot_inode_match = False
    else:
        boot_inode_match = False

    # Provably dead across reboot on the same host on a verified local filesystem
    # (never fast-reap across cloud-synced/networked mounts where two hosts may
    # share a default hostname such as "localhost" or "fedora").
    if (
        same_host
        and local_fs
        and boot_inode_match
        and owner_boot is not None
        and my_boot is not None
        and owner_boot != my_boot
    ):
        return True

    # Provably dead within the same local kernel boot when both caller and owner
    # used flock on the exact same verified local filesystem inode.
    if (
        same_host
        and caller_holds_flock
        and owner.get("flock_held") is True
        and owner_boot is not None
        and my_boot is not None
        and owner_boot == my_boot
        and same_root_inode
    ):
        return True

    same_pid_ns = (
        owner_ns is None or my_ns is None or owner_ns == my_ns
    )
    if same_host and same_pid_ns:
        alive = alive_checker(pid)
        if alive is True:
            owner_ticks = owner.get("pid_start_ticks")
            current_ticks = process_start_ticks(pid)
            if (
                isinstance(owner_ticks, int)
                and not isinstance(owner_ticks, bool)
                and current_ticks is not None
                and owner_ticks != current_ticks
            ):
                # PID was recycled after the original lock owner exited.
                alive = False
    else:
        alive = None

    if force_stale_lock and same_host and alive is False:
        return True

    age = now - float(started)
    if age <= stale_after:
        return False
    if force_stale_lock:
        return True
    if not same_host:
        return False
    return alive is False


@contextmanager
def guard_termination() -> Iterator[None]:
    """Translate one main-thread SIGTERM into TerminationRequested while shielding rollback."""

    if threading.current_thread() is not threading.main_thread() or not hasattr(signal, "SIGTERM"):
        yield
        return

    fired = False
    previous = signal.getsignal(signal.SIGTERM)

    def _handler(_signum: int, _frame: Any) -> None:
        nonlocal fired
        if fired:
            return
        fired = True
        raise TerminationRequested("received SIGTERM; unwinding cleanly")

    signal.signal(signal.SIGTERM, _handler)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


__all__ = [
    "build_lock_owner_metadata",
    "current_pid_namespace",
    "guard_termination",
    "host_boot_id",
    "is_local_kernel_filesystem",
    "may_reap_lock_owner",
    "process_alive",
    "process_start_ticks",
]
