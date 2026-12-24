"""Read-only CLI identity probes and confined transport snapshot publication."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Sequence

from .json_utils import strict_json_loads
from .paths import (
    VaultSelectionError,
    assert_write_selection,
    resolve_vault_root,
    short_system_errors,
    shown_path,
)

STALE_AFTER_DAYS = 7
MAX_TRANSPORT_SNAPSHOT_BYTES = 8 * 1024 * 1024
MAX_PROBE_OUTPUT_BYTES = 8192
# Before 1.15.1 a command that took a moment printed nothing when a script ran
# it, so an empty answer could not be told from "no matches".
# https://obsidian.md/changelog/2026-11-12-desktop-v1.15.1/ (checked 2026-12-22)
MINIMUM_SCRIPTED_VERSION = (1, 15, 1)

USAGE_TEXT = """Detect the supported Obsidian CLI and write a normalized transport snapshot.

Official Obsidian CLI syntax is `obsidian version`. The detector never treats
binary presence alone, a legacy --version response, or exit status zero alone
as proof of capability.

Usage:
  bash scripts/detect-transport.sh [--vault PATH] [--force] [--quiet]
  bash scripts/detect-transport.sh --peek [--vault PATH]
  bash scripts/detect-transport.sh [PATH]          # legacy positional vault

--peek is strictly read-only with respect to the vault. It neither creates
.vault-meta nor refreshes transport.json."""


def _stop_probe(process: subprocess.Popen) -> None:
    """Kill a timed-out probe and its session; native Windows has no killpg."""
    killpg = getattr(os, "killpg", None)
    try:
        if killpg is not None and hasattr(signal, "SIGKILL"):
            killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
    except PermissionError:
        try:
            process.kill()
        except OSError:
            pass
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        try:
            process.kill()
            process.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            pass


def _is_wsl() -> bool:
    if os.environ.get("WSL_DISTRO_NAME"):
        return True
    try:
        release = Path("/proc/sys/kernel/osrelease").read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return False
    return "microsoft" in release.casefold()


def _find_official_binary() -> str | None:
    """Find the CLI; on WSL the Windows install names it `Obsidian.com`."""
    found = shutil.which("obsidian")
    if found is None and _is_wsl():
        found = shutil.which("Obsidian.com")
    return found


def _app_version(raw_output: str) -> tuple[int, int, int] | None:
    """Read the app version, not the installer version printed after it."""
    match = re.search(
        r"\b(\d+)\.(\d+)(?:\.(\d+))?(?= \(installer\b)", raw_output
    ) or re.search(r"\b(\d+)\.(\d+)(?:\.(\d+))?\b", raw_output)
    if match is None:
        return None
    return int(match[1]), int(match[2]), int(match[3] or 0)


def probe_selected_vault(
    binary: str, vault: str, *, timeout: float = 5.0
) -> tuple[bool, str]:
    """Prove the selected path and exact read command before preferring CLI.

    No note body is requested. A version string alone cannot establish this
    identity. All subprocesses share one bounded probe budget.
    """
    deadline = time.monotonic() + timeout

    def run(arguments: list[str], *, program: str = binary) -> tuple[int, str]:
        with tempfile.TemporaryFile() as output:
            process = None
            try:
                process = subprocess.Popen(
                    [program, *arguments],
                    cwd=vault,
                    stdin=subprocess.DEVNULL,
                    stdout=output,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
                code = process.wait(timeout=max(0.01, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                if process is not None:
                    _stop_probe(process)
                return 124, "selected-vault probe exceeded its time budget"
            except OSError as exc:
                return (
                    126,
                    f"cannot execute selected-vault probe: {exc.__class__.__name__}",
                )
            output.seek(0)
            raw = output.read(MAX_PROBE_OUTPUT_BYTES + 1)
            if len(raw) > MAX_PROBE_OUTPUT_BYTES:
                return (
                    2,
                    f"selected-vault probe response exceeded {MAX_PROBE_OUTPUT_BYTES} bytes",
                )
            return code, raw.decode("utf-8", errors="replace").strip()

    code, response = run(["vault", "info=path"])
    if code or not response or "\n" in response or "\r" in response:
        return (
            False,
            "Cannot confirm the selected vault path. Open/register that vault or use filesystem fallback.",
        )
    if re.match(r"[A-Za-z]:[\\/]|\\\\", response) and _is_wsl():
        # The Windows CLI answers with a Windows path.
        translator = shutil.which("wslpath")
        if translator:
            code, translated = run(["-u", response], program=translator)
            if code == 0:
                response = translated
    try:
        path = Path(response)
        if not path.is_absolute() or path.resolve(strict=True) != Path(vault).resolve(
            strict=True
        ):
            return (
                False,
                "CLI resolved a different or unrecognized vault path; filesystem fallback selected.",
            )
    except (OSError, RuntimeError, ValueError):
        return (
            False,
            "CLI returned an invalid vault path; filesystem fallback selected.",
        )
    code, help_text = run(["help", "read"])
    error_shaped = re.search(
        r"(?im)^\s*(?:error|err|fatal|exception|failed|unknown|unsupported)(?:\s*[:\-]|\s+)",
        help_text,
    )
    if code or "path=" not in help_text or error_shaped:
        return (
            False,
            "CLI exact path read capability could not be confirmed; filesystem fallback selected.",
        )
    return True, ""


def _parse_args(argv: Sequence[str]) -> tuple[str, bool, bool, str | None]:
    mode = "write"
    force = False
    quiet = False
    vault_input = ""
    positional_vault = ""

    def fail_usage(message: str) -> None:
        print(f"ERR: {message}", file=sys.stderr)
        print(USAGE_TEXT, file=sys.stderr)
        raise SystemExit(3)

    index = 0
    args = list(argv)
    while index < len(args):
        token = args[index]
        if token == "--peek":
            mode = "peek"
        elif token == "--force":
            force = True
        elif token == "--quiet":
            quiet = True
        elif token == "--vault":
            if index + 1 >= len(args) or not args[index + 1]:
                fail_usage("--vault requires a path")
            if vault_input:
                fail_usage("--vault may be specified only once")
            vault_input = args[index + 1]
            index += 1
        elif token.startswith("--vault="):
            if vault_input:
                fail_usage("--vault may be specified only once")
            vault_input = token[len("--vault=") :]
            if not vault_input:
                fail_usage("--vault requires a path")
        elif token in {"-h", "--help"}:
            print(USAGE_TEXT)
            raise SystemExit(0)
        elif token == "--":
            rest = args[index + 1 :]
            if len(rest) > 1:
                fail_usage("only one positional vault path is accepted")
            if len(rest) == 1:
                positional_vault = rest[0]
            break
        elif token.startswith("-"):
            fail_usage(f"unknown option: {token}")
        else:
            if positional_vault:
                fail_usage("only one positional vault path is accepted")
            positional_vault = token
        index += 1

    if vault_input and positional_vault:
        fail_usage("use either --vault or a positional vault path, not both")
    return mode, force, quiet, (vault_input or positional_vault or None)


def _is_fresh_snapshot(path: Path) -> bool:
    try:
        age = time.time() - os.path.getmtime(path)
    except OSError:
        return False
    return age < STALE_AFTER_DAYS * 86400


def _snapshot_data_is_valid(data: Any, vault_root: str) -> bool:
    return (
        isinstance(data, dict)
        and data.get("schema_version") == 1
        and data.get("vault_root") == vault_root
        and isinstance(data.get("preferred"), str)
        and isinstance(data.get("fallback_chain"), list)
        and all(isinstance(item, str) and item for item in data["fallback_chain"])
        and isinstance(data.get("available"), dict)
        and isinstance(data["available"].get("cli"), dict)
        and isinstance(data["available"].get("filesystem"), dict)
        # App selection/reachability can change while a cached version stays fresh.
        # Never reuse a CLI preference without the current identity probes.
        and data.get("preferred") != "cli"
    )


def _run_version_probe(binary: str, vault_root: str, *, timeout: float = 5.0) -> tuple[int, str]:
    with tempfile.TemporaryFile() as output:
        process = None
        try:
            process = subprocess.Popen(
                [binary, "version"],
                cwd=vault_root,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                env=dict(os.environ),
                start_new_session=True,
            )
            try:
                returncode = process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                _stop_probe(process)
                returncode = 124
                output.write(
                    b"\nERR: obsidian version probe timed out after 5 seconds\n"
                )
        except OSError as exc:
            returncode = 126
            output.write(
                f"ERR: cannot execute obsidian CLI: {exc.__class__.__name__}\n".encode(
                    "utf-8"
                )
            )
        output.seek(0)
        payload = output.read(MAX_PROBE_OUTPUT_BYTES + 1)
    if len(payload) > MAX_PROBE_OUTPUT_BYTES:
        payload = payload[:MAX_PROBE_OUTPUT_BYTES] + b"\n[output truncated]\n"
    return returncode, payload.decode("utf-8", errors="replace").strip()


def _classify_cli(
    kind: str,
    binary: str,
    vault_root: str,
    exit_code: int,
    raw_output: str,
) -> tuple[str, bool, bool | None, str, str]:
    if kind == "missing":
        return (
            "missing",
            False,
            None,
            "",
            "Obsidian CLI is not on PATH. Enable Command line interface in Obsidian Settings > General > Advanced.",
        )
    if kind == "legacy":
        return ("unsupported", False, None, "", raw_output)

    lowered = raw_output.casefold()
    app_patterns = (
        "unable to find obsidian",
        "app is not running",
        "app not running",
        "obsidian is not running",
        "no running obsidian",
        "unable to connect",
        "failed to connect",
        "connection refused",
        "could not connect",
        "ipc connection",
    )
    unsupported_patterns = (
        "unknown command",
        "unrecognized command",
        "unsupported command",
        "command not found: version",
        "requires obsidian 1.12",
        "requires the obsidian 1.12",
        "command line interface is not enabled",
        "command line interface is disabled",
        "cli is disabled",
        "enable command line interface",
    )
    if any(pattern in lowered for pattern in app_patterns):
        return (
            "app_not_running",
            False,
            False,
            "",
            raw_output or "Obsidian is not running or the CLI could not connect.",
        )
    if any(pattern in lowered for pattern in unsupported_patterns):
        return (
            "unsupported",
            False,
            None,
            "",
            raw_output or "Installed binary does not support 'obsidian version'.",
        )
    if exit_code != 0:
        return (
            "capability_error",
            False,
            None,
            "",
            raw_output or f"'obsidian version' exited with status {exit_code}.",
        )
    if re.search(
        r"(?im)^\s*(?:error|err|fatal|exception|failed)(?:\s*[:\-]|\s+)", raw_output
    ):
        return ("capability_error", False, None, "", raw_output)
    if not raw_output:
        return (
            "capability_error",
            False,
            None,
            "",
            "'obsidian version' returned no version output.",
        )
    version = _app_version(raw_output)
    if version is None:
        return (
            "capability_error",
            False,
            None,
            "",
            f"'obsidian version' returned an unrecognized response: {raw_output}",
        )
    version_string = next(
        (line.strip() for line in raw_output.splitlines() if line.strip()), ""
    )
    if version < MINIMUM_SCRIPTED_VERSION:
        minimum = ".".join(str(part) for part in MINIMUM_SCRIPTED_VERSION)
        return (
            "unsupported",
            False,
            True,
            version_string,
            f"Obsidian {minimum} or newer is needed for scripted CLI use; older "
            "versions can print nothing. Update Obsidian or use filesystem reads.",
        )
    identity_verified, identity_diagnostic = probe_selected_vault(binary, vault_root)
    if not identity_verified:
        return ("vault_unverified", False, True, version_string, identity_diagnostic)
    return ("ready", True, True, version_string, "")


@short_system_errors()
def detect_transport_main(
    argv: Sequence[str] | None = None, *, plugin_root: Path | None = None
) -> int:
    from .transaction import (
        MutationLock,
        TransactionError,
        _atomic_vault_write,
        read_vault_regular,
    )

    mode, force, quiet, vault_arg = _parse_args(sys.argv[1:] if argv is None else argv)
    resolved_plugin_root = (
        plugin_root
        if plugin_root is not None
        else Path(__file__).resolve().parent.parent
    )

    def log(message: str) -> None:
        if not quiet:
            print(message, file=sys.stderr)

    cwd = Path.cwd()
    try:
        if vault_arg is None:
            try:
                selected = resolve_vault_root(
                    None,
                    start=cwd,
                    plugin_root=resolved_plugin_root,
                    allow_uninitialized=False,
                )
            except VaultSelectionError as exc:
                if exc.code != "VAULT_NOT_FOUND":
                    raise
                selected = resolve_vault_root(
                    str(cwd),
                    start=cwd,
                    plugin_root=resolved_plugin_root,
                    allow_uninitialized=True,
                )
        else:
            selected = resolve_vault_root(
                vault_arg,
                start=cwd,
                plugin_root=resolved_plugin_root,
                allow_uninitialized=True,
            )
        if mode == "write":
            assert_write_selection(selected)
    except VaultSelectionError as exc:
        print(f"ERR {exc.code}: {exc}", file=sys.stderr)
        return 2

    vault_path = selected.root
    vault_str = str(vault_path)
    try:
        initial_stat = os.stat(vault_path, follow_symlinks=False)
    except OSError as exc:
        print(f"ERR: cannot identify vault root: {shown_path(str(exc))}", file=sys.stderr)
        return 2
    if not stat.S_ISDIR(initial_stat.st_mode):
        print(f"ERR: vault root is not a directory: {shown_path(vault_path)}", file=sys.stderr)
        return 2
    expected_identity = (initial_stat.st_dev, initial_stat.st_ino)

    meta_dir = vault_path / ".vault-meta"
    output_file = meta_dir / "transport.json"

    if meta_dir.is_symlink() or (meta_dir.exists() and not meta_dir.is_dir()):
        print(f"ERR: .vault-meta is not a safe directory: {shown_path(meta_dir)}", file=sys.stderr)
        return 2
    if output_file.is_symlink() or (output_file.exists() and not output_file.is_file()):
        print(
            f"ERR: transport snapshot is not a safe regular file: {shown_path(output_file)}",
            file=sys.stderr,
        )
        return 2

    if (
        mode == "write"
        and not force
        and output_file.is_file()
        and not output_file.is_symlink()
    ):
        if _is_fresh_snapshot(output_file):
            cached_text: str | None = None
            cached_valid = False
            try:
                cached_raw = read_vault_regular(
                    vault_path,
                    ".vault-meta/transport.json",
                    limit=MAX_TRANSPORT_SNAPSHOT_BYTES,
                )
                if cached_raw is not None:
                    cached_text = cached_raw.decode("utf-8")
                    cached_valid = _snapshot_data_is_valid(
                        strict_json_loads(cached_text), vault_str
                    )
            except (
                OSError,
                UnicodeError,
                json.JSONDecodeError,
                ValueError,
                TransactionError,
            ):
                cached_valid = False
            if cached_valid and cached_text is not None:
                log(
                    f"transport.json is fresh (<{STALE_AFTER_DAYS}d). Use --force to refresh."
                )
                sys.stdout.write(cached_text)
                return 0
            log("transport.json is fresh but invalid; refreshing it.")

    cli_binary = ""
    cli_kind = "missing"
    cli_exit_code = -1
    cli_output = ""

    candidate = _find_official_binary()
    if candidate:
        cli_binary = candidate
        cli_kind = "official"
        cli_exit_code, cli_output = _run_version_probe(cli_binary, vault_str)
    else:
        legacy = shutil.which("obsidian-cli")
        if legacy:
            cli_binary = legacy
            cli_kind = "legacy"
            cli_exit_code = -1
            cli_output = "Legacy obsidian-cli found; enable and register the official obsidian CLI."

    status, usable, app_running, version_string, diagnostic = _classify_cli(
        cli_kind, cli_binary, vault_str, cli_exit_code, cli_output
    )
    present = cli_kind != "missing"
    preferred = "cli" if usable else "filesystem"
    chain = ["cli", "filesystem"] if usable else ["filesystem"]
    manual_override = False

    def require_selected_vault() -> bool:
        try:
            current = os.stat(vault_path, follow_symlinks=False)
        except OSError as exc:
            print(
                f"ERR: selected vault changed during transport detection: {shown_path(str(exc))}",
                file=sys.stderr,
            )
            return False
        if (
            not stat.S_ISDIR(current.st_mode)
            or (current.st_dev, current.st_ino) != expected_identity
        ):
            print(
                "ERR: selected vault changed during transport detection",
                file=sys.stderr,
            )
            return False
        return True

    if not require_selected_vault():
        return 2

    existing: dict[str, Any] = {}
    try:
        existing_raw = read_vault_regular(
            vault_path,
            ".vault-meta/transport.json",
            limit=MAX_TRANSPORT_SNAPSHOT_BYTES,
        )
        if existing_raw is not None:
            parsed = strict_json_loads(existing_raw.decode("utf-8"))
            if isinstance(parsed, dict):
                existing = parsed
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError, TransactionError):
        existing = {}

    if not require_selected_vault():
        return 2

    if existing.get("manual_override") is True:
        candidate_preferred = existing.get("preferred")
        candidate_chain = existing.get("fallback_chain")
        if (
            isinstance(candidate_preferred, str)
            and candidate_preferred
            and isinstance(candidate_chain, list)
            and candidate_chain
            and all(isinstance(item, str) and item for item in candidate_chain)
        ):
            manual_override = True
            preferred = (
                candidate_preferred
                if candidate_preferred != "cli" or usable
                else "filesystem"
            )
            chain = (
                list(candidate_chain)
                if usable
                else [item for item in candidate_chain if item != "cli"]
            )
            if not chain:
                chain = ["filesystem"]

    report = {
        "schema_version": 1,
        "detected_at": dt.datetime.now(dt.timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z"),
        "host": socket.gethostname(),
        "vault_root": vault_str,
        "manual_override": manual_override,
        "preferred": preferred,
        "fallback_chain": chain,
        "available": {
            "cli": {
                "present": present,
                "usable": usable,
                "status": status,
                "binary": cli_binary,
                "probe": "obsidian version",
                "exit_code": None if cli_exit_code < 0 else cli_exit_code,
                "version_string": version_string,
                "diagnostic": diagnostic,
                "obsidian_app_running": app_running,
                "selected_vault_verified": usable,
                "identity_probe": "obsidian vault info=path",
                "capability_probe": "obsidian help read",
            },
            "filesystem": {
                "present": True,
                "vault_root": vault_str,
                "note": "universal fallback; uses the agent host's filesystem tools directly",
            },
        },
    }
    serialized = (
        json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    )
    payload = serialized.encode("utf-8")

    if mode == "peek":
        sys.stdout.write(serialized)
        return 0

    expected_lock_identity = {
        "state": "existing",
        "device": expected_identity[0],
        "inode": expected_identity[1],
    }
    root_fd = -1
    meta_fd = -1
    try:
        with MutationLock(
            vault_path, expected_vault_identity=expected_lock_identity
        ) as lock:
            root_fd = lock.duplicate_root_fd()
            meta_fd = lock.duplicate_parent_fd()
            _atomic_vault_write(
                vault_path,
                ".vault-meta/transport.json",
                payload,
                mode=0o644,
                root_fd=root_fd,
                meta_fd=meta_fd,
            )
    except (TransactionError, VaultSelectionError, OSError, ValueError) as exc:
        print(
            f"ERR: cannot publish a confined transport snapshot: {shown_path(str(exc))}",
            file=sys.stderr,
        )
        return 2
    finally:
        if meta_fd >= 0:
            os.close(meta_fd)
        if root_fd >= 0:
            os.close(root_fd)

    sys.stdout.write(serialized)
    log(f"Wrote: {shown_path(output_file)}")
    log("Probe: obsidian version")
    return 0


if __name__ == "__main__":
    raise SystemExit(detect_transport_main())
