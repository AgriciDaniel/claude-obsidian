#!/usr/bin/env python3
"""Hermetic provenance ledger and migration tests."""

from __future__ import annotations

import builtins
import hashlib
import json
import os
import socket
import sys
import tempfile
import unicodedata
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from claude_obsidian.ledgers import (
    CLAIM_SCHEMA,
    LedgerValidationError,
    SOURCE_SCHEMA,
    migrate_legacy_manifest,
    migration_bundle,
    source_is_stale,
    stable_source_id,
    validate_claim_ledger,
    validate_source_ledger,
)
from claude_obsidian.transaction import (
    BUNDLE_SCHEMA,
    TransactionConflict,
    TransactionValidationError,
    apply_bundle,
    inspect_bundle,
)
import claude_obsidian.transaction as transaction_module
import claude_obsidian.ledgers as ledgers_module


def bind_unix_socket(target: Path) -> socket.socket:
    """Bind by name inside the folder: AF_UNIX paths stop at about 100 bytes."""

    unix_socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    previous = os.getcwd()
    os.chdir(target.parent)
    try:
        unix_socket.bind(target.name)
    except BaseException:
        unix_socket.close()
        raise
    finally:
        os.chdir(previous)
    return unix_socket


def make_vault(root: Path) -> Path:
    (root / ".obsidian").mkdir(parents=True)
    (root / "wiki/meta/ledgers").mkdir(parents=True)
    (root / ".raw").mkdir()
    return root


def test_stable_source_ids() -> None:
    one = stable_source_id("file", ".raw/a.md", "a" * 64)
    two = stable_source_id("file", ".raw/a.md", "a" * 64)
    assert one == two and one.startswith("src-")
    assert one != stable_source_id("file", ".raw/a.md", "b" * 64)
    assert stable_source_id("file", ".raw/café.md", "a" * 64) != stable_source_id(
        "file", ".raw/cafe\u0301.md", "a" * 64
    )
    assert stable_source_id("file", ".raw/a.md", "a" * 64) != stable_source_id(
        "file", " .raw/a.md ", "a" * 64
    )


def test_migration_preserves_manifest_and_is_idempotent() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        source = vault / ".raw/a.md"
        source.write_text("source\n")
        manifest = {
            "version": 1,
            "sources": {
                ".raw/a.md": {
                    "hash": "legacy",
                    "ingested_at": "2026-01-02",
                    "pages_created": ["wiki/sources/A.md"],
                }
            },
            "address_map": {},
        }
        legacy_path = vault / ".raw/.manifest.json"
        legacy_path.write_text(json.dumps(manifest, indent=2))
        before = legacy_path.read_bytes()
        operation = migration_bundle(
            vault, operation_id="migrate", generated_at="2026-07-11T00:00:00Z"
        )
        result = apply_bundle(vault, operation)
        assert (
            SOURCE_SCHEMA
            in (vault / "wiki/meta/ledgers/source-ledger.json").read_text()
        )
        # Ledgers are written in the compact canonical form; the workspace
        # config stays indented for people.
        for relative in (
            "wiki/meta/ledgers/source-ledger.json",
            "wiki/meta/ledgers/claim-ledger.json",
        ):
            text = (vault / relative).read_text(encoding="utf-8")
            assert text == json.dumps(
                json.loads(text), sort_keys=True, ensure_ascii=False,
                separators=(",", ":"),
            ) + "\n", relative
        assert "\n  " in (vault / ".claude-obsidian.json").read_text()
        assert (
            CLAIM_SCHEMA in (vault / "wiki/meta/ledgers/claim-ledger.json").read_text()
        )
        assert legacy_path.read_bytes() == before
        assert apply_bundle(vault, operation) == result
        rerun = migration_bundle(
            vault, operation_id="migrate-again", generated_at="2026-07-11T01:00:00Z"
        )
        assert rerun["writes"] == []
        sources, claims = migrate_legacy_manifest(
            vault, generated_at="2026-07-11T00:00:00Z"
        )
        assert validate_source_ledger(sources, vault_root=vault) == []
        assert claims["claims"] == {}


def test_migration_preserves_unresolved_legacy_batch_as_manual_source() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        batch_locator = "sources/day0/2026-07-16-day0-exports"
        payload = vault / ".raw/sources/day0/export.json"
        payload.parent.mkdir(parents=True)
        payload.write_text('{"source":"real payload"}\n', encoding="utf-8")
        page = vault / "wiki/sources/Day 0.md"
        page.parent.mkdir(parents=True)
        page.write_text("# Day 0\n", encoding="utf-8")
        manifest = {
            "version": 1,
            "sources": {
                batch_locator: {
                    "hash": "52ffa724ac942c32",
                    "ingested_at": "2026-07-16",
                    "pages_created": ["wiki/sources/Day 0.md"],
                    "note": "Batch of 4 read-only files",
                }
            },
        }
        legacy_path = vault / ".raw/.manifest.json"
        legacy_path.write_text(
            json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8"
        )
        legacy_before = legacy_path.read_bytes()

        raw_root = vault / ".raw/sources"
        raw_identities = {
            (raw_root.stat().st_dev, raw_root.stat().st_ino),
            (payload.parent.stat().st_dev, payload.parent.stat().st_ino),
        }
        real_listdir = os.listdir
        real_scandir = os.scandir

        def is_raw_payload_directory(value: object) -> bool:
            try:
                metadata = (
                    os.fstat(value)
                    if isinstance(value, int)
                    else os.stat(value)  # type: ignore[arg-type]
                )
            except (OSError, TypeError, ValueError):
                return False
            return (metadata.st_dev, metadata.st_ino) in raw_identities

        def guarded_listdir(path: object = ".") -> list[str]:
            if is_raw_payload_directory(path):
                raise AssertionError("migration must not enumerate raw payloads")
            return real_listdir(path)  # type: ignore[arg-type]

        def guarded_scandir(path: object = ".") -> os.ScandirIterator[str]:
            if is_raw_payload_directory(path):
                raise AssertionError("migration must not enumerate raw payloads")
            return real_scandir(path)  # type: ignore[arg-type]

        transaction_module.os.listdir = guarded_listdir
        transaction_module.os.scandir = guarded_scandir
        try:
            sources, claims = migrate_legacy_manifest(
                vault, generated_at="2026-07-17T00:00:00Z"
            )
        finally:
            transaction_module.os.listdir = real_listdir
            transaction_module.os.scandir = real_scandir
        source_id = stable_source_id("manual", batch_locator, None)
        assert sources["sources"] == {
            source_id: {
                "origin": {"kind": "manual", "locator": batch_locator},
                "content_kind": "other",
                "title": "2026-07-16-day0-exports",
                "authority": "unknown",
                "content_sha256": None,
                "ingested_at": "2026-07-16",
                "retrieved_at": None,
                "refresh_due": None,
                "review_status": "unreviewed",
                "independence_key": None,
                "pages": ["wiki/sources/Day 0.md"],
                "supersedes": None,
            }
        }
        assert validate_source_ledger(sources, vault_root=vault) == []
        assert claims["claims"] == {}
        assert "52ffa724ac942c32" not in json.dumps(sources)
        assert ".raw/sources/day0/export.json" not in json.dumps(sources)

        operation = migration_bundle(
            vault,
            operation_id="migrate-batch",
            generated_at="2026-07-17T00:00:00Z",
        )
        apply_bundle(vault, operation)
        assert legacy_path.read_bytes() == legacy_before
        assert payload.read_text(encoding="utf-8") == '{"source":"real payload"}\n'
        canonical_path = vault / "wiki/meta/ledgers/source-ledger.json"
        canonical_before = canonical_path.read_bytes()

        file_path = vault / batch_locator
        file_path.parent.mkdir(parents=True)
        file_path.write_text("later file\n", encoding="utf-8")
        rerun = migration_bundle(
            vault,
            operation_id="migrate-batch-again",
            generated_at="2026-07-18T00:00:00Z",
        )
        assert rerun["writes"] == []
        assert canonical_path.read_bytes() == canonical_before


def test_migration_accepts_more_read_preconditions_than_writes() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        source_count = transaction_module.MAX_TRANSACTION_WRITES + 1
        legacy_sources: dict[str, dict[str, object]] = {}
        for index in range(source_count):
            locator = f".raw/legacy/source-{index:04d}.txt"
            source = vault / locator
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_text(f"source {index}\n", encoding="utf-8")
            legacy_sources[locator] = {
                "ingested_at": "2026-07-17",
                "pages_created": [],
            }
        (vault / ".raw/.manifest.json").write_text(
            json.dumps({"version": 1, "sources": legacy_sources}, sort_keys=True),
            encoding="utf-8",
        )

        operation = migration_bundle(
            vault,
            operation_id="migrate-large-read-set",
            generated_at="2026-07-17T00:00:00Z",
        )
        assert len(operation["writes"]) == 3
        assert len(operation["read_preconditions"]) == source_count
        plan = inspect_bundle(vault, operation)
        assert plan["valid"] is True
        assert len(plan["changed_paths"]) == 3


def test_migration_plan_changes_if_batch_locator_appears_before_apply() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        locator = "sources/research/2026-07-17-batch"
        (vault / ".raw/.manifest.json").write_text(
            json.dumps(
                {
                    "sources": {
                        locator: {
                            "hash": "163d1efedba075cb",
                            "ingested_at": "2026-07-17",
                            "pages_created": [],
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        absent = migration_bundle(
            vault,
            operation_id="batch-absent",
            generated_at="2026-07-17T00:00:00Z",
        )
        reviewed = inspect_bundle(vault, absent)
        absent_write = next(
            write
            for write in absent["writes"]
            if write["path"] == "wiki/meta/ledgers/source-ledger.json"
        )
        absent_sources = json.loads(absent_write["content"])["sources"]
        assert set(absent_sources) == {stable_source_id("manual", locator, None)}
        assert absent["read_preconditions"] == {locator: None}

        source_path = vault / locator
        source_path.parent.mkdir(parents=True)
        source_path.write_text("now present\n", encoding="utf-8")
        try:
            apply_bundle(
                vault,
                absent,
                approved_plan_sha256=reviewed["approval_sha256"],
            )
        except TransactionConflict as exc:
            assert exc.code == "READ_PRECONDITION_MISMATCH"
        else:
            raise AssertionError(
                "the original approved absent-source plan must be rejected"
            )
        assert not (vault / "wiki/meta/ledgers/source-ledger.json").exists()

        digest = hashlib.sha256(b"now present\n").hexdigest()
        present = migration_bundle(
            vault,
            operation_id="batch-absent",
            generated_at="2026-07-17T00:00:00Z",
        )
        present_write = next(
            write
            for write in present["writes"]
            if write["path"] == "wiki/meta/ledgers/source-ledger.json"
        )
        present_sources = json.loads(present_write["content"])["sources"]
        assert set(present_sources) == {stable_source_id("file", locator, digest)}
        assert present["read_preconditions"] == {locator: digest}
        assert present != absent
        try:
            apply_bundle(
                vault,
                present,
                approved_plan_sha256=reviewed["approval_sha256"],
            )
        except TransactionValidationError as exc:
            assert exc.code == "PLAN_CHANGED"
        else:
            raise AssertionError("stale manual-source approval must be rejected")
        assert not (vault / "wiki/meta/ledgers/source-ledger.json").exists()


def test_migration_original_plan_rejects_unsafe_locator_state_changes() -> None:
    node_kinds = ["directory", "symlink", "broken_symlink"]
    if hasattr(socket, "AF_UNIX"):
        node_kinds.append("socket")
    for node_kind in node_kinds:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            vault = make_vault(base / "vault")
            locator = ".raw/u"
            (vault / ".raw/.manifest.json").write_text(
                json.dumps(
                    {
                        "sources": {
                            locator: {
                                "ingested_at": "2026-07-17",
                                "pages_created": [],
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            operation = migration_bundle(
                vault,
                operation_id=f"stale-{node_kind}",
                generated_at="2026-07-17T00:00:00Z",
            )
            reviewed = inspect_bundle(vault, operation)
            target = vault / locator
            target.parent.mkdir(parents=True, exist_ok=True)
            unix_socket: socket.socket | None = None
            if node_kind == "directory":
                target.mkdir()
            elif node_kind == "symlink":
                outside = base / "outside.txt"
                outside.write_text("outside\n", encoding="utf-8")
                target.symlink_to(outside)
            elif node_kind == "broken_symlink":
                target.symlink_to(base / "missing.txt")
            else:
                unix_socket = bind_unix_socket(target)
            try:
                try:
                    apply_bundle(
                        vault,
                        operation,
                        approved_plan_sha256=reviewed["approval_sha256"],
                    )
                except (TransactionConflict, TransactionValidationError) as exc:
                    assert exc.code in {
                        "READ_PRECONDITION_MISMATCH",
                        "SYMLINK_WRITE_PATH",
                        "UNSAFE_READ_PRECONDITION",
                        "UNSAFE_VAULT_PATH",
                    }
                else:
                    raise AssertionError(
                        f"the original plan must reject a new {node_kind} locator"
                    )
                assert not (
                    vault / "wiki/meta/ledgers/source-ledger.json"
                ).exists()
            finally:
                if unix_socket is not None:
                    unix_socket.close()


def test_migration_original_plan_rejects_uninspectable_locator() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        locator = "sources/research/uninspectable-batch"
        (vault / ".raw/.manifest.json").write_text(
            json.dumps(
                {
                    "sources": {
                        locator: {
                            "ingested_at": "2026-07-17",
                            "pages_created": [],
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        operation = migration_bundle(
            vault,
            operation_id="uninspectable-after-review",
            generated_at="2026-07-17T00:00:00Z",
        )
        reviewed = inspect_bundle(vault, operation)
        real_safe_hash = transaction_module._safe_hash

        def denied_safe_hash(
            vault_root: Path,
            relative: str,
            *,
            root_fd: int | None = None,
            meta_fd: int | None = None,
            existing: bool = False,
        ) -> str | None:
            if relative == locator:
                raise PermissionError("synthetic permission denial")
            return real_safe_hash(
                vault_root,
                relative,
                root_fd=root_fd,
                meta_fd=meta_fd,
                existing=existing,
            )

        transaction_module._safe_hash = denied_safe_hash
        try:
            try:
                apply_bundle(
                    vault,
                    operation,
                    approved_plan_sha256=reviewed["approval_sha256"],
                )
            except TransactionValidationError as exc:
                assert exc.code == "UNSAFE_READ_PRECONDITION"
            else:
                raise AssertionError("an uninspectable locator must fail closed")
        finally:
            transaction_module._safe_hash = real_safe_hash
        assert not (vault / "wiki/meta/ledgers/source-ledger.json").exists()


def test_migration_locked_recheck_rolls_back_and_allows_clean_retry() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        locator = ".raw/locked-batch"
        (vault / ".raw/.manifest.json").write_text(
            json.dumps(
                {
                    "sources": {
                        locator: {
                            "ingested_at": "2026-07-17",
                            "pages_created": [],
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        operation = migration_bundle(
            vault,
            operation_id="locked-read-recheck",
            generated_at="2026-07-17T00:00:00Z",
        )
        reviewed = inspect_bundle(vault, operation)
        target = vault / locator
        real_check = transaction_module._assert_read_preconditions
        checks = 0

        def change_after_locked_prepare(
            vault_root: Path,
            bundle: dict[str, object],
            *,
            root_fd: int | None = None,
            meta_fd: int | None = None,
        ) -> None:
            nonlocal checks
            checks += 1
            if checks == 3:
                target.write_text("appeared after locked prepare\n", encoding="utf-8")
            real_check(
                vault_root,
                bundle,
                root_fd=root_fd,
                meta_fd=meta_fd,
            )

        transaction_module._assert_read_preconditions = change_after_locked_prepare
        try:
            try:
                apply_bundle(
                    vault,
                    operation,
                    approved_plan_sha256=reviewed["approval_sha256"],
                )
            except TransactionConflict as exc:
                assert exc.code == "READ_PRECONDITION_MISMATCH"
            else:
                raise AssertionError("the locked prewrite recheck must reject drift")
        finally:
            transaction_module._assert_read_preconditions = real_check
        assert checks == 3
        source_path = vault / "wiki/meta/ledgers/source-ledger.json"
        claim_path = vault / "wiki/meta/ledgers/claim-ledger.json"
        assert not source_path.exists()
        assert not claim_path.exists()
        transaction_path = (
            vault
            / ".vault-meta/transactions/locked-read-recheck/journal.json"
        )
        journal = json.loads(transaction_path.read_text(encoding="utf-8"))
        assert journal["state"] == "rolled-back"
        assert journal["applied"] == []

        target.unlink()
        result = apply_bundle(
            vault,
            operation,
            approved_plan_sha256=reviewed["approval_sha256"],
        )
        assert result["status"] == "complete"
        assert source_path.is_file()
        assert claim_path.is_file()
        retry_journal = json.loads(transaction_path.read_text(encoding="utf-8"))
        assert retry_journal["state"] == "complete"


def test_migration_missing_fallback_never_masks_unsafe_existing_nodes() -> None:
    node_kinds = ["directory", "symlink", "broken_symlink"]
    if hasattr(socket, "AF_UNIX"):
        node_kinds.append("socket")
    for node_kind in node_kinds:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            vault = make_vault(base / "vault")
            locator = ".raw/unsafe-source"
            target = vault / locator
            unix_socket: socket.socket | None = None
            if node_kind == "directory":
                target.mkdir()
            elif node_kind == "symlink":
                outside = base / "outside.txt"
                outside.write_text("outside\n", encoding="utf-8")
                target.symlink_to(outside)
            elif node_kind == "broken_symlink":
                target.symlink_to(base / "missing.txt")
            else:
                unix_socket = bind_unix_socket(target)
            (vault / ".raw/.manifest.json").write_text(
                json.dumps(
                    {
                        "sources": {
                            locator: {
                                "ingested_at": "2026-07-17",
                                "pages_created": [],
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            try:
                try:
                    migrate_legacy_manifest(
                        vault, generated_at="2026-07-17T00:00:00Z"
                    )
                except LedgerValidationError as exc:
                    assert "cannot inspect source safely" in str(exc)
                else:
                    raise AssertionError(
                        f"{node_kind} source must not become a manual legacy record"
                    )
            finally:
                if unix_socket is not None:
                    unix_socket.close()


def test_migration_rejects_non_nfc_file_aliases_portably() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        nfd = ".raw/cafe\u0301.md"
        (vault / nfd).write_bytes(b"legacy bytes\n")
        manifest = {
            "version": 1,
            "sources": {
                nfd: {"pages_created": ["wiki/sources/NFD.md"]},
            },
        }
        (vault / ".raw/.manifest.json").write_text(
            json.dumps(manifest), encoding="utf-8"
        )
        try:
            migrate_legacy_manifest(vault, generated_at="2026-07-11T00:00:00Z")
        except LedgerValidationError as exc:
            assert any(nfd in error["path"] for error in exc.errors)
            assert "cannot inspect source safely" in str(exc)
        else:
            raise AssertionError(
                "non-NFC legacy paths must fail before portable aliasing"
            )
        assert not (vault / "wiki/meta/ledgers/source-ledger.json").exists()


def test_migration_never_reads_a_symlinked_legacy_manifest() -> None:
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        vault = make_vault(base / "vault")
        outside = base / "outside-manifest.json"
        outside.write_text(
            json.dumps(
                {
                    "sources": {
                        ".raw/a.md": {"pages_created": ["EXTERNAL_MIGRATION_SENTINEL"]}
                    }
                }
            ),
            encoding="utf-8",
        )
        (vault / ".raw/.manifest.json").symlink_to(outside)
        try:
            migration_bundle(
                vault,
                operation_id="symlinked-migration",
                generated_at="2026-07-11T00:00:00Z",
            )
        except TransactionValidationError as exc:
            assert exc.code in {"PATH_OUTSIDE_VAULT", "SYMLINK_WRITE_PATH"}
            assert "EXTERNAL_MIGRATION_SENTINEL" not in str(exc)
        else:
            raise AssertionError("migration must reject a symlinked legacy manifest")


def test_migration_rejects_malformed_existing_canonical_ledgers() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        target = vault / "wiki/meta/ledgers/source-ledger.json"
        target.write_text('{"schema":"wrong","sources":{}}\n', encoding="utf-8")
        before = target.read_bytes()
        try:
            migration_bundle(
                vault,
                operation_id="invalid-existing-ledger",
                generated_at="2026-07-11T00:00:00Z",
            )
        except LedgerValidationError as exc:
            assert "source-ledger.json.schema" in str(exc.errors)
        else:
            raise AssertionError("malformed canonical ledger must block migration")
        assert target.read_bytes() == before


def test_migration_rejects_non_object_or_lossy_legacy_manifest_records() -> None:
    cases = (
        [],
        {"sources": {".raw/a.md": "not-an-object"}},
        {"sources": {".raw/a.md": {"pages_created": "wiki/A.md"}}},
    )
    for value in cases:
        with tempfile.TemporaryDirectory() as td:
            vault = make_vault(Path(td) / "vault")
            (vault / ".raw/.manifest.json").write_text(
                json.dumps(value), encoding="utf-8"
            )
            try:
                migration_bundle(
                    vault,
                    operation_id="malformed-legacy",
                    generated_at="2026-07-11T00:00:00Z",
                )
            except LedgerValidationError:
                pass
            else:
                raise AssertionError("lossy legacy migration must fail closed")


def test_migration_rejects_non_scalar_legacy_paths_without_crashing() -> None:
    invalid_source = json.loads('".raw/\\ud800"')
    invalid_page = json.loads('"wiki/\\ud800.md"')
    cases = (
        {"sources": {invalid_source: {"pages_created": []}}},
        {"sources": {".raw/a.md": {"pages_created": [invalid_page]}}},
    )
    for value in cases:
        with tempfile.TemporaryDirectory() as td:
            vault = make_vault(Path(td) / "vault")
            (vault / ".raw/.manifest.json").write_text(
                json.dumps(value), encoding="utf-8"
            )
            before = (vault / ".raw/.manifest.json").read_bytes()
            try:
                migration_bundle(
                    vault,
                    operation_id="non-scalar-legacy",
                    generated_at="2026-07-11T00:00:00Z",
                )
            except LedgerValidationError as exc:
                assert exc.errors
            else:
                raise AssertionError("non-scalar legacy paths must fail closed")
            assert (vault / ".raw/.manifest.json").read_bytes() == before


def test_migration_rejects_duplicate_json_object_keys() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        (vault / ".raw/a.md").write_text("source\n", encoding="utf-8")
        manifest = (
            '{"sources":{".raw/a.md":{"pages_created":["wiki/sources/First.md"]},'
            '".raw/a.md":{"pages_created":["wiki/sources/Second.md"]}}}'
        )
        path = vault / ".raw/.manifest.json"
        path.write_text(manifest, encoding="utf-8")
        before = path.read_bytes()
        try:
            migration_bundle(
                vault,
                operation_id="duplicate-legacy-key",
                generated_at="2026-07-11T00:00:00Z",
            )
        except LedgerValidationError as exc:
            assert "duplicate JSON object key" in str(exc)
        else:
            raise AssertionError("duplicate legacy JSON keys must fail closed")
        assert path.read_bytes() == before


def test_source_validation_and_staleness() -> None:
    source = {
        "origin": {"kind": "url", "locator": "http://example.com"},
        "content_kind": "webpage",
        "title": "X",
        "authority": "official",
        "content_sha256": None,
        "ingested_at": None,
        "retrieved_at": "2026-01-01",
        "refresh_due": "2026-02-01",
        "review_status": "active",
        "independence_key": "example",
        "pages": [],
        "supersedes": None,
    }
    ledger = {
        "schema": SOURCE_SCHEMA,
        "generated_at": "2026-01-01T00:00:00Z",
        "sources": {"src-x": source},
    }
    errors = validate_source_ledger(ledger)
    assert any("HTTPS" in error["message"] for error in errors)
    source["origin"]["locator"] = "https://user:password@example.com/private"
    errors = validate_source_ledger(ledger)
    assert any("userinfo credentials" in error["message"] for error in errors)
    for locator in (
        "https://example.com/object?X-Amz-Signature=secret",
        "https://example.com/object?X-Amz-Credential=AKIAEXAMPLE",
        "https://example.com/object?X-Amz-Security-Token=secret",
        "https://example.com/object?AWSAccessKeyId=AKIAEXAMPLE",
        "https://example.com/object?passwd=x",
        "https://example.com/object?user_pwd=x",
        "https://example.com/object?jwt=x",
        "https://example.com/object?sessionid=x",
        "https://example.com/object?code_verifier=x&bearer=x",
    ):
        source["origin"]["locator"] = locator
        errors = validate_source_ledger(ledger)
        assert any(
            "sensitive URL query parameter" in error["message"] for error in errors
        )
    source["origin"]["locator"] = "https://example.com"
    source_id = stable_source_id("url", "https://example.com", None)
    ledger["sources"] = {source_id: source}
    assert validate_source_ledger(ledger) == []
    assert source_is_stale(source, as_of=date(2026, 7, 11))


def test_claim_acceptance_requires_fresh_independent_support() -> None:
    source_template = {
        "origin": {"kind": "url", "locator": "https://example.com"},
        "content_kind": "webpage",
        "title": "X",
        "authority": "official",
        "content_sha256": None,
        "ingested_at": None,
        "retrieved_at": "2026-07-01",
        "refresh_due": "2027-01-01",
        "review_status": "active",
        "independence_key": "publisher-a",
        "pages": [],
        "supersedes": None,
    }
    sources = {"schema": SOURCE_SCHEMA, "sources": {"src-a": source_template}}
    claim = {
        "text": "A falsifiable claim.",
        "location": {"path": "wiki/A.md", "anchor": "Claim"},
        "risk": "high",
        "assessment": "accepted",
        "confidence": "high",
        "evidence": [{"source_id": "src-a", "relation": "supports", "locator": None}],
        "reviewed_at": "2026-07-11",
        "supersedes": None,
        "notes": None,
    }
    claims = {
        "schema": CLAIM_SCHEMA,
        "generated_at": "2026-07-11T00:00:00Z",
        "claims": {"clm-a": claim},
    }
    errors = validate_claim_ledger(claims, sources, as_of=date(2026, 7, 11))
    assert any("two independent" in error["message"] for error in errors)
    duplicate = dict(source_template)
    duplicate["independence_key"] = None
    original_key = source_template["independence_key"]
    source_template["independence_key"] = None
    sources["sources"]["src-duplicate"] = duplicate
    claim["evidence"].append(
        {"source_id": "src-duplicate", "relation": "supports", "locator": None}
    )
    errors = validate_claim_ledger(claims, sources, as_of=date(2026, 7, 11))
    assert any("two independent" in error["message"] for error in errors)
    claim["evidence"].pop()
    sources["sources"].pop("src-duplicate")
    source_template["independence_key"] = original_key
    rejected = dict(source_template)
    rejected["origin"] = {"kind": "url", "locator": "https://rejected.example"}
    rejected["authority"] = "synthetic"
    rejected["review_status"] = "rejected"
    rejected["refresh_due"] = "2026-01-01"
    rejected["independence_key"] = "publisher-rejected"
    sources["sources"]["src-rejected"] = rejected
    claim["evidence"].append(
        {"source_id": "src-rejected", "relation": "supports", "locator": None}
    )
    errors = validate_claim_ledger(claims, sources, as_of=date(2026, 7, 11))
    assert any("two independent" in error["message"] for error in errors)
    second = dict(source_template)
    second["origin"] = {"kind": "url", "locator": "https://other.example"}
    second["independence_key"] = "publisher-b"
    sources["sources"]["src-b"] = second
    claim["evidence"].append(
        {"source_id": "src-b", "relation": "supports", "locator": None}
    )
    assert validate_claim_ledger(claims, sources, as_of=date(2026, 7, 11)) == []


def test_missing_freshness_synthetic_sources_and_malformed_evidence_fail_closed() -> (
    None
):
    source = {
        "origin": {"kind": "url", "locator": "https://example.com/source"},
        "content_kind": "synthetic",
        "title": "Source",
        "authority": "official",
        "content_sha256": None,
        "ingested_at": None,
        "retrieved_at": None,
        "refresh_due": None,
        "review_status": "active",
        "independence_key": None,
        "pages": [],
        "supersedes": None,
    }
    sources = {"schema": SOURCE_SCHEMA, "sources": {"src-a": source}}
    source_errors = validate_source_ledger(sources)
    assert any("refresh_due" in error["path"] for error in source_errors)
    assert any("synthetic" in error["message"] for error in source_errors)
    claim = {
        "text": "A claim.",
        "location": {"path": "wiki/A.md", "anchor": None},
        "risk": "normal",
        "assessment": "accepted",
        "confidence": "high",
        "evidence": [{"source_id": [], "relation": [], "locator": None}],
        "reviewed_at": "2026-07-11",
    }
    claims = {
        "schema": CLAIM_SCHEMA,
        "generated_at": "2026-07-11T00:00:00Z",
        "claims": {"clm-a": claim},
    }
    errors = validate_claim_ledger(claims, sources, as_of=date(2026, 7, 11))
    assert any("source_id" in error["path"] for error in errors)
    assert any("fresh active support" in error["message"] for error in errors)


def test_independence_cannot_override_duplicate_origin_or_content() -> None:
    def source(locator: str, key: str, digest: str | None = None) -> dict:
        return {
            "origin": {"kind": "url", "locator": locator},
            "content_kind": "webpage",
            "title": locator,
            "authority": "official",
            "content_sha256": digest,
            "ingested_at": None,
            "retrieved_at": "2026-07-01",
            "refresh_due": "2027-01-01",
            "review_status": "active",
            "independence_key": key,
            "pages": [],
            "supersedes": None,
        }

    claim = {
        "text": "High-risk claim.",
        "location": {"path": "wiki/A.md", "anchor": None},
        "risk": "high",
        "assessment": "accepted",
        "confidence": "high",
        "evidence": [
            {"source_id": "src-a", "relation": "supports", "locator": None},
            {"source_id": "src-b", "relation": "supports", "locator": None},
        ],
        "reviewed_at": "2026-07-11",
    }
    claims = {
        "schema": CLAIM_SCHEMA,
        "generated_at": "2026-07-11T00:00:00Z",
        "claims": {"clm-a": claim},
    }
    same_origin = {
        "schema": SOURCE_SCHEMA,
        "sources": {
            "src-a": source("https://example.com/same", "declared-a"),
            "src-b": source("https://example.com/same", "declared-b"),
        },
    }
    errors = validate_claim_ledger(claims, same_origin, as_of=date(2026, 7, 11))
    assert any("two independent" in error["message"] for error in errors)

    same_uri_spelling = {
        "schema": SOURCE_SCHEMA,
        "sources": {
            "src-a": source("https://example.com/doc?q=%7E", "declared-a"),
            "src-b": source("https://example.com/doc?q=%7e", "declared-b"),
        },
    }
    errors = validate_claim_ledger(claims, same_uri_spelling, as_of=date(2026, 7, 11))
    assert any("two independent" in error["message"] for error in errors)

    same_ipv6_endpoint = {
        "schema": SOURCE_SCHEMA,
        "sources": {
            "src-a": source("https://[2001:db8::1]/doc", "declared-a"),
            "src-b": source("https://[2001:0db8:0:0:0:0:0:1]/doc", "declared-b"),
        },
    }
    errors = validate_claim_ledger(claims, same_ipv6_endpoint, as_of=date(2026, 7, 11))
    assert any("two independent" in error["message"] for error in errors)

    same_iri_spelling = {
        "schema": SOURCE_SCHEMA,
        "sources": {
            "src-a": source("https://example.com/café?q=naïve", "declared-a"),
            "src-b": source("https://example.com/caf%C3%A9?q=na%C3%AFve", "declared-b"),
        },
    }
    errors = validate_claim_ledger(claims, same_iri_spelling, as_of=date(2026, 7, 11))
    assert any("two independent" in error["message"] for error in errors)

    same_registered_name = {
        "schema": SOURCE_SCHEMA,
        "sources": {
            "src-a": source("https://example.com/doc", "declared-a"),
            "src-b": source("https://%65xa%6Dple.com/doc", "declared-b"),
        },
    }
    errors = validate_claim_ledger(
        claims, same_registered_name, as_of=date(2026, 7, 11)
    )
    assert any("two independent" in error["message"] for error in errors)

    same_idn_registered_name = {
        "schema": SOURCE_SCHEMA,
        "sources": {
            "src-a": source("https://café.example/doc", "declared-a"),
            "src-b": source("https://caf%C3%A9.example/doc", "declared-b"),
        },
    }
    errors = validate_claim_ledger(
        claims, same_idn_registered_name, as_of=date(2026, 7, 11)
    )
    assert any("two independent" in error["message"] for error in errors)

    same_unicode_key = {
        "schema": SOURCE_SCHEMA,
        "sources": {
            "src-a": source("https://one.example/doc", "café"),
            "src-b": source("https://two.example/doc", "cafe\u0301"),
        },
    }
    errors = validate_claim_ledger(claims, same_unicode_key, as_of=date(2026, 7, 11))
    assert any("two independent" in error["message"] for error in errors)

    scoped_ipv6 = {
        "schema": SOURCE_SCHEMA,
        "sources": {
            "src-a": source("https://[fe80::1%25eth0]/doc", "declared-a"),
            "src-b": source("https://[fe80::1%eth0]/doc", "declared-b"),
        },
    }
    errors = validate_claim_ledger(claims, scoped_ipv6, as_of=date(2026, 7, 11))
    assert any("fresh active support" in error["message"] for error in errors)
    for source_id, record in scoped_ipv6["sources"].items():
        source_ledger = {
            "schema": SOURCE_SCHEMA,
            "generated_at": "2026-07-11T00:00:00Z",
            "sources": {source_id: record},
        }
        source_errors = validate_source_ledger(source_ledger, as_of=date(2026, 7, 11))
        assert any("malformed" in error["message"] for error in source_errors)

    digest = "a" * 64
    same_bytes = {
        "schema": SOURCE_SCHEMA,
        "sources": {
            "src-a": source("https://one.example/source", "one", digest),
            "src-b": source("https://two.example/mirror", "two", digest),
        },
    }
    errors = validate_claim_ledger(claims, same_bytes, as_of=date(2026, 7, 11))
    assert any("two independent" in error["message"] for error in errors)


def _all_pairs_independent_group_count(
    supporting: list[tuple[str, dict[str, object]]],
) -> int:
    identities: list[set[str]] = []
    for source_id, source in supporting:
        values = {f"source:{source_id}"}
        origin = source.get("origin")
        if isinstance(origin, dict):
            kind, locator = origin.get("kind"), origin.get("locator")
            if isinstance(kind, str) and isinstance(locator, str):
                values.add(
                    f"origin:{kind.casefold()}:{ledgers_module._canonical_locator(kind, locator)}"
                )
        content_hash = source.get("content_sha256")
        if isinstance(content_hash, str) and content_hash:
            values.add(f"content:{content_hash.casefold()}")
        declared = source.get("independence_key")
        if isinstance(declared, str) and declared.strip():
            normalized_key = unicodedata.normalize(
                "NFC", unicodedata.normalize("NFC", declared.strip()).casefold()
            )
            values.add(f"declared:{normalized_key}")
        identities.append(values)

    parents = list(range(len(identities)))

    def find(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    def union(left: int, right: int) -> None:
        left_root, right_root = find(left), find(right)
        if left_root != right_root:
            parents[right_root] = left_root

    for left in range(len(identities)):
        for right in range(left + 1, len(identities)):
            if identities[left].intersection(identities[right]):
                union(left, right)
    return len({find(index) for index in range(len(identities))})


def test_independence_grouping_matches_all_pairs_oracle_and_is_order_independent() -> None:
    supporting: list[tuple[str, dict[str, object]]] = [
        (
            "src-a",
            {
                "origin": {"kind": "url", "locator": "https://EXAMPLE.com/doc?q=%7e"},
                "content_sha256": "a" * 64,
                "independence_key": "publisher-a",
            },
        ),
        (
            "src-b",
            {
                "origin": {"kind": "URL", "locator": "https://example.com/doc?q=~"},
                "content_sha256": "B" * 64,
                "independence_key": "publisher-b",
            },
        ),
        (
            "src-c",
            {
                "origin": {"kind": "url", "locator": "https://other.example/doc"},
                "content_sha256": "b" * 64,
                "independence_key": "café",
            },
        ),
        (
            "src-d",
            {
                "origin": {"kind": "file", "locator": ".raw/d.md"},
                "content_sha256": "d" * 64,
                "independence_key": " CAFE\u0301 ",
            },
        ),
        (
            "src-e",
            {
                "origin": {"kind": "manual", "locator": "unique-e"},
                "content_sha256": None,
                "independence_key": None,
            },
        ),
        (
            "src-e",
            {
                "origin": {"kind": "manual", "locator": "unique-f"},
                "content_sha256": None,
                "independence_key": None,
            },
        ),
    ]
    variants = [supporting, list(reversed(supporting)), supporting[2:] + supporting[:2]]
    expected = _all_pairs_independent_group_count(supporting)
    assert expected == 2
    for variant in variants:
        assert _all_pairs_independent_group_count(variant) == expected
        assert ledgers_module._independent_group_count(variant) == expected


def test_independence_grouping_has_linear_identity_scan_bound() -> None:
    count = 1000
    supporting = [
        (
            f"src-{index}",
            {
                "origin": {"kind": "manual", "locator": f"manual-{index}"},
                "content_sha256": None,
                "independence_key": f"publisher-{index}",
            },
        )
        for index in range(count)
    ]
    yielded = 0

    def counted_range(*args: int) -> range:
        nonlocal yielded
        result = builtins.range(*args)
        yielded += len(result)
        return result

    assert not hasattr(ledgers_module, "range")
    ledgers_module.range = counted_range  # type: ignore[attr-defined]
    try:
        assert ledgers_module._independent_group_count(supporting) == count
    finally:
        del ledgers_module.range
    assert yielded <= count * 2, yielded


def _unsupported_claim(path: str, anchor: str | None, index: int) -> dict[str, object]:
    return {
        "text": f"Unsupported claim {index}.",
        "location": {"path": path, "anchor": anchor},
        "risk": "normal",
        "assessment": "unsupported",
        "confidence": "low",
        "evidence": [],
        "reviewed_at": None,
        "supersedes": None,
        "notes": None,
    }


def test_claim_page_reads_and_anchor_parses_are_cached_per_exact_path() -> None:
    claims = {
        f"clm-{index:04d}": _unsupported_claim(
            "wiki/Shared.md", "Known" if index % 2 else None, index
        )
        for index in range(1998)
    }
    claims["clm-1998"] = _unsupported_claim("wiki/Planned.md", None, 1998)
    claims["clm-1999"] = _unsupported_claim("wiki/Planned.md", "Planned", 1999)
    ledger = {
        "schema": CLAIM_SCHEMA,
        "generated_at": "2026-07-11T00:00:00Z",
        "claims": claims,
    }
    sources = {"schema": SOURCE_SCHEMA, "sources": {}}
    reader_calls: list[str] = []
    parser_calls: list[str] = []

    def reader(path: str) -> bytes | None:
        reader_calls.append(path)
        assert path == "wiki/Shared.md"
        return b"# Known\n"

    original_parser = ledgers_module._markdown_anchor_sets

    def parser(text: str) -> tuple[set[str], set[str]]:
        parser_calls.append(text)
        return original_parser(text)

    ledgers_module._markdown_anchor_sets = parser
    try:
        errors = validate_claim_ledger(
            ledger,
            sources,
            as_of=date(2026, 7, 11),
            vault_root=Path("/synthetic-vault"),
            planned_files={"wiki/Planned.md": b"# Planned\n"},
            file_reader=reader,
        )
    finally:
        ledgers_module._markdown_anchor_sets = original_parser
    assert errors == []
    assert reader_calls == ["wiki/Shared.md"]
    assert parser_calls == ["# Known\n", "# Planned\n"]


def test_unindexed_anchor_page_is_a_validation_error_not_an_assertion() -> None:
    ledger = {
        "schema": CLAIM_SCHEMA,
        "generated_at": "2026-07-11T00:00:00Z",
        "claims": {"clm-0001": _unsupported_claim("wiki/A.md", "Known", 1)},
    }
    original_parser = ledgers_module._markdown_anchor_sets
    # Break the anchor-index invariant; the validator must fail closed with
    # its own error type even when assertions are disabled (python -O).
    ledgers_module._markdown_anchor_sets = lambda text: None
    try:
        validate_claim_ledger(
            ledger,
            {"schema": SOURCE_SCHEMA, "sources": {}},
            as_of=date(2026, 7, 11),
            vault_root=Path("/synthetic-vault"),
            file_reader=lambda path: b"# Known\n",
        )
    except LedgerValidationError as exc:
        assert exc.errors[0]["path"] == "claims.clm-0001.location.anchor", exc.errors
        assert "anchors were not indexed" in str(exc)
    else:
        raise AssertionError("an unindexed anchor page must be a validation error")
    finally:
        ledgers_module._markdown_anchor_sets = original_parser


def test_claim_page_failure_cache_preserves_paths_and_is_local_to_one_call() -> None:
    pages: dict[str, bytes | None | Exception] = {
        "wiki/Missing.md": None,
        "wiki/Blocked.md": OSError("blocked by fixture"),
        "wiki/Bad.md": b"\xff",
        "wiki/NoAnchorBad.md": b"\xff",
    }
    claims: dict[str, dict[str, object]] = {}
    for offset, (label, path) in enumerate(
        (
            ("missing", "wiki/Missing.md"),
            ("blocked", "wiki/Blocked.md"),
            ("bad", "wiki/Bad.md"),
            ("noanchor", "wiki/NoAnchorBad.md"),
        )
    ):
        for suffix in ("a", "b"):
            claim_id = f"clm-{label}-{suffix}"
            anchor = None if label == "noanchor" else "Found"
            claims[claim_id] = _unsupported_claim(path, anchor, offset)
    ledger = {
        "schema": CLAIM_SCHEMA,
        "generated_at": "2026-07-11T00:00:00Z",
        "claims": claims,
    }
    sources = {"schema": SOURCE_SCHEMA, "sources": {}}
    calls: list[str] = []

    def reader(path: str) -> bytes | None:
        calls.append(path)
        value = pages[path]
        if isinstance(value, Exception):
            raise value
        return value

    errors = validate_claim_ledger(
        ledger,
        sources,
        as_of=date(2026, 7, 11),
        vault_root=Path("/synthetic-vault"),
        file_reader=reader,
    )
    assert calls == sorted(pages)
    expected_error_paths = {
        f"claims.clm-{label}-{suffix}.location.path"
        for label in ("missing", "blocked", "bad")
        for suffix in ("a", "b")
    }
    assert {error["path"] for error in errors} == expected_error_paths
    assert sum(error["message"] == "claim page does not exist" for error in errors) == 2
    assert sum(
        "cannot verify page: blocked by fixture" in error["message"]
        for error in errors
    ) == 2
    assert sum(error["message"] == "claim page is not UTF-8" for error in errors) == 2
    assert all("noanchor" not in error["path"] for error in errors)

    pages.update({path: b"# Found\n" for path in pages})
    calls.clear()
    assert validate_claim_ledger(
        ledger,
        sources,
        as_of=date(2026, 7, 11),
        vault_root=Path("/synthetic-vault"),
        file_reader=reader,
    ) == []
    assert calls == sorted(pages)


def test_malformed_url_origins_never_count_as_evidence() -> None:
    def source(locator: str) -> dict:
        return {
            "origin": {"kind": "url", "locator": locator},
            "content_kind": "webpage",
            "title": "Source",
            "authority": "official",
            "content_sha256": None,
            "ingested_at": None,
            "retrieved_at": "2026-07-01",
            "refresh_due": "2027-01-01",
            "review_status": "active",
            "independence_key": None,
            "pages": [],
            "supersedes": None,
        }

    malformed = (
        "https://bad one.example/evidence",
        "https://bad-two.example/evidence\nignored",
        "https://bad_two.example/evidence",
        "https://-bad.example/evidence",
        "https://example..com/evidence",
        "https://example.com/raw space",
        "https://example.com/<raw>",
        "https://example.com\\evil",
        "https://0x7f000001/evidence",
        "https://0x7f.0.0.1/evidence",
        "https://0x7f.0x0.0x0.0x1/evidence",
        "https://faß.de/evidence",
        "https://example.com/evidence#",
    )
    for index, locator in enumerate(malformed):
        record = source(locator)
        ledger = {
            "schema": SOURCE_SCHEMA,
            "generated_at": "2026-07-11T00:00:00Z",
            "sources": {f"src-invalid-{index}": record},
        }
        errors = validate_source_ledger(ledger, as_of=date(2026, 7, 11))
        assert any("malformed" in error["message"] for error in errors), locator

    sources = {
        "schema": SOURCE_SCHEMA,
        "sources": {
            "src-a": source(malformed[0]),
            "src-b": source(malformed[1]),
        },
    }
    claim = {
        "text": "High-risk malformed-origin claim.",
        "location": {"path": "wiki/A.md", "anchor": None},
        "risk": "high",
        "assessment": "accepted",
        "confidence": "high",
        "evidence": [
            {"source_id": "src-a", "relation": "supports", "locator": None},
            {"source_id": "src-b", "relation": "supports", "locator": None},
        ],
        "reviewed_at": "2026-07-11",
        "supersedes": None,
        "notes": None,
    }
    claims = {
        "schema": CLAIM_SCHEMA,
        "generated_at": "2026-07-11T00:00:00Z",
        "claims": {"clm-malformed": claim},
    }
    errors = validate_claim_ledger(claims, sources, as_of=date(2026, 7, 11))
    assert any("fresh active support" in error["message"] for error in errors)
    assert any("two independent" in error["message"] for error in errors)

    legacy_numeric_sources = {
        "schema": SOURCE_SCHEMA,
        "sources": {
            "src-a": source("https://127.0.0.1/evidence"),
            "src-b": source("https://0x7f000001/evidence"),
        },
    }
    errors = validate_claim_ledger(
        claims, legacy_numeric_sources, as_of=date(2026, 7, 11)
    )
    assert any("two independent" in error["message"] for error in errors)

    idna_deviation_sources = {
        "schema": SOURCE_SCHEMA,
        "sources": {
            "src-a": source("https://faß.de/evidence"),
            "src-b": source("https://xn--fa-hia.de/evidence"),
        },
    }
    errors = validate_claim_ledger(
        claims, idna_deviation_sources, as_of=date(2026, 7, 11)
    )
    assert any("two independent" in error["message"] for error in errors)

    distinct_idna_sources = {
        "schema": SOURCE_SCHEMA,
        "sources": {
            "src-a": source("https://fass.de/evidence"),
            "src-b": source("https://xn--fa-hia.de/evidence"),
        },
    }
    assert (
        validate_claim_ledger(claims, distinct_idna_sources, as_of=date(2026, 7, 11))
        == []
    )

    valid_locator = "https://example.com/encoded%20space"
    valid_id = stable_source_id("url", valid_locator, None)
    valid_ledger = {
        "schema": SOURCE_SCHEMA,
        "generated_at": "2026-07-11T00:00:00Z",
        "sources": {valid_id: source(valid_locator)},
    }
    assert validate_source_ledger(valid_ledger, as_of=date(2026, 7, 11)) == []


def test_active_file_source_must_exist_and_match_its_hash() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        source = vault / ".raw/source.bin"
        source.write_bytes(b"actual bytes")
        record = {
            "origin": {"kind": "file", "locator": ".raw/source.bin"},
            "content_kind": "document",
            "title": "Source",
            "authority": "primary",
            "content_sha256": "0" * 64,
            "ingested_at": "2026-07-01",
            "retrieved_at": None,
            "refresh_due": "2027-01-01",
            "review_status": "active",
            "independence_key": None,
            "pages": ["wiki/A.md"],
            "supersedes": None,
        }
        ledger = {
            "schema": SOURCE_SCHEMA,
            "generated_at": "2026-07-11T00:00:00Z",
            "sources": {"src-file": record},
        }
        errors = validate_source_ledger(ledger, vault_root=vault)
        assert any("current file bytes" in error["message"] for error in errors)
        record["origin"]["locator"] = ".raw/missing.bin"
        errors = validate_source_ledger(ledger, vault_root=vault)
        assert any("does not exist" in error["message"] for error in errors)


def test_atomic_ingest_validates_planned_raw_evidence() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        raw_path = ".raw/captured/source.bin"
        raw_bytes = b"planned evidence bytes"
        digest = hashlib.sha256(raw_bytes).hexdigest()
        source_id = stable_source_id("file", raw_path, digest)
        source_ledger = {
            "schema": SOURCE_SCHEMA,
            "generated_at": "2026-07-11T00:00:00Z",
            "sources": {
                source_id: {
                    "origin": {"kind": "file", "locator": raw_path},
                    "content_kind": "document",
                    "title": "Planned source",
                    "authority": "primary",
                    "content_sha256": digest,
                    "ingested_at": "2026-07-11",
                    "retrieved_at": None,
                    "refresh_due": "2027-01-01",
                    "review_status": "active",
                    "independence_key": None,
                    "pages": ["wiki/A.md"],
                    "supersedes": None,
                }
            },
        }
        claim_ledger = {
            "schema": CLAIM_SCHEMA,
            "generated_at": "2026-07-11T00:00:00Z",
            "claims": {
                "clm-planned": {
                    "text": "The planned source was ingested.",
                    "location": {"path": "wiki/A.md", "anchor": None},
                    "risk": "normal",
                    "assessment": "accepted",
                    "confidence": "high",
                    "evidence": [
                        {
                            "source_id": source_id,
                            "relation": "supports",
                            "locator": None,
                        }
                    ],
                    "reviewed_at": "2026-07-11",
                }
            },
        }
        paths = (
            raw_path,
            "wiki/A.md",
            "wiki/meta/ledgers/source-ledger.json",
            "wiki/meta/ledgers/claim-ledger.json",
        )
        operation = {
            "schema": BUNDLE_SCHEMA,
            "operation_id": "planned-evidence",
            "operation_type": "ingest",
            "expected_hashes": {path: None for path in paths},
            "writes": [
                {"path": raw_path, "mode": "create", "content": raw_bytes.decode()},
                {
                    "path": "wiki/A.md",
                    "mode": "create",
                    "content": "---\ntype: concept\n---\n# A\n",
                },
                {
                    "path": "wiki/meta/ledgers/source-ledger.json",
                    "mode": "create",
                    "content": json.dumps(source_ledger),
                },
                {
                    "path": "wiki/meta/ledgers/claim-ledger.json",
                    "mode": "create",
                    "content": json.dumps(claim_ledger),
                },
            ],
        }
        apply_bundle(vault, operation)
        assert (vault / raw_path).read_bytes() == raw_bytes


def test_provenance_page_and_anchor_locations_must_resolve() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        raw = vault / ".raw/source.bin"
        raw.write_bytes(b"source")
        digest = hashlib.sha256(raw.read_bytes()).hexdigest()
        source = {
            "origin": {"kind": "file", "locator": ".raw/source.bin"},
            "content_kind": "document",
            "title": "Source",
            "authority": "primary",
            "content_sha256": digest,
            "ingested_at": "2026-07-01",
            "retrieved_at": None,
            "refresh_due": "2027-01-01",
            "review_status": "active",
            "independence_key": None,
            "pages": ["wiki/Missing.md"],
            "supersedes": None,
        }
        sources = {
            "schema": SOURCE_SCHEMA,
            "generated_at": "2026-07-11T00:00:00Z",
            "sources": {"src-file": source},
        }
        errors = validate_source_ledger(sources, vault_root=vault)
        assert any("linked page does not exist" in error["message"] for error in errors)

        page = vault / "wiki/A.md"
        page.write_text("# Known heading\n", encoding="utf-8")
        claim = {
            "text": "Located claim.",
            "location": {"path": "wiki/A.md", "anchor": "Missing heading"},
            "risk": "normal",
            "assessment": "accepted",
            "confidence": "high",
            "evidence": [
                {"source_id": "src-file", "relation": "supports", "locator": None}
            ],
            "reviewed_at": "2026-07-11",
        }
        claims = {
            "schema": CLAIM_SCHEMA,
            "generated_at": "2026-07-11T00:00:00Z",
            "claims": {"clm-a": claim},
        }
        errors = validate_claim_ledger(
            claims, sources, as_of=date(2026, 7, 11), vault_root=vault
        )
        assert any("anchor does not exist" in error["message"] for error in errors)
        claim["location"]["path"] = "wiki/AlsoMissing.md"
        claim["location"]["anchor"] = None
        errors = validate_claim_ledger(
            claims, sources, as_of=date(2026, 7, 11), vault_root=vault
        )
        assert any("claim page does not exist" in error["message"] for error in errors)


def test_temporal_identity_and_contradiction_rules_fail_closed() -> None:
    canonical = stable_source_id("url", "https://EXAMPLE.com:443/doc", None)
    assert canonical == stable_source_id("url", "https://example.com/doc", None)
    assert canonical == stable_source_id("url", "https://example.com/a/../doc", None)
    assert canonical == stable_source_id("url", "https://example.com/%64oc", None)
    assert stable_source_id(
        "url", "https://example.com/a%2Fb", None
    ) != stable_source_id("url", "https://example.com/a/b", None)
    canonical_query = stable_source_id("url", "https://example.com/doc?q=%7E", None)
    assert canonical_query == stable_source_id(
        "url", "https://example.com/doc?q=%7e", None
    )
    assert canonical_query == stable_source_id(
        "url", "https://example.com/doc?q=~", None
    )
    assert stable_source_id(
        "url", "https://example.com/doc?q=%2f", None
    ) == stable_source_id("url", "https://example.com/doc?q=%2F", None)
    assert stable_source_id(
        "url", "https://example.com/doc?q=%2F", None
    ) != stable_source_id("url", "https://example.com/doc?q=/", None)
    assert stable_source_id("url", "https://example.com/doc", None) != stable_source_id(
        "url", "https://example.com/doc?", None
    )
    canonical_ipv6 = stable_source_id("url", "https://[2001:db8::1]/doc", None)
    assert canonical_ipv6 == stable_source_id(
        "url", "https://[2001:0db8:0:0:0:0:0:1]/doc", None
    )
    canonical_host = stable_source_id("url", "https://example.com/doc", None)
    assert canonical_host == stable_source_id(
        "url", "https://%65xa%6Dple.com/doc", None
    )
    canonical_idn_host = stable_source_id("url", "https://café.example/doc", None)
    assert canonical_idn_host == stable_source_id(
        "url", "https://caf%C3%A9.example/doc", None
    )
    assert canonical_idn_host == stable_source_id(
        "url", "https://xn--caf-dma.example/doc", None
    )
    canonical_iri = stable_source_id("url", "https://example.com/café?q=naïve", None)
    assert canonical_iri == stable_source_id(
        "url", "https://example.com/caf%C3%A9?q=na%C3%AFve", None
    )
    assert canonical_iri == stable_source_id(
        "url", "https://example.com/cafe%CC%81?q=nai%CC%88ve", None
    )

    source_id = stable_source_id("url", "https://example.com/source", None)
    source = {
        "origin": {"kind": "url", "locator": "https://example.com/source"},
        "content_kind": "webpage",
        "title": "Source",
        "authority": "official",
        "content_sha256": None,
        "ingested_at": None,
        "retrieved_at": "2099-01-01",
        "refresh_due": "2099-02-01",
        "review_status": "active",
        "independence_key": None,
        "pages": [],
        "supersedes": None,
    }
    sources = {
        "schema": SOURCE_SCHEMA,
        "generated_at": "2026-07-11T00:00:00Z",
        "sources": {source_id: source},
    }
    errors = validate_source_ledger(sources, as_of=date(2026, 7, 11))
    assert any("after the audit date" in error["message"] for error in errors)
    source["retrieved_at"] = "2026-07-11NOT-A-DATE"
    errors = validate_source_ledger(sources, as_of=date(2026, 7, 11))
    assert any("ISO date" in error["message"] for error in errors)

    source["retrieved_at"] = "2026-07-01"
    source["refresh_due"] = "2027-01-01"
    claim = {
        "text": "Temporal claim.",
        "location": {"path": "wiki/A.md", "anchor": None},
        "risk": "normal",
        "assessment": "accepted",
        "confidence": "high",
        "evidence": [{"source_id": source_id, "relation": "supports", "locator": None}],
        "reviewed_at": "2020-01-01",
    }
    claims = {
        "schema": CLAIM_SCHEMA,
        "generated_at": "2026-07-11T00:00:00Z",
        "claims": {"clm-temporal": claim},
    }
    errors = validate_claim_ledger(claims, sources, as_of=date(2026, 7, 11))
    assert any("fresh active support" in error["message"] for error in errors)
    claim["reviewed_at"] = "2099-01-01"
    errors = validate_claim_ledger(claims, sources, as_of=date(2026, 7, 11))
    assert any("review date must not be after" in error["message"] for error in errors)

    claim["reviewed_at"] = "2026-07-11"
    second_id = stable_source_id("url", "https://other.example/source", None)
    second = dict(source)
    second["origin"] = {"kind": "url", "locator": "https://other.example/source"}
    sources["sources"][second_id] = second
    claim["evidence"].append(
        {"source_id": second_id, "relation": "contradicts", "locator": None}
    )
    errors = validate_claim_ledger(claims, sources, as_of=date(2026, 7, 11))
    assert any("contradictory evidence" in error["message"] for error in errors)


def test_code_and_comment_examples_are_not_claim_anchors() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        page = vault / "wiki/A.md"
        page.write_text(
            "# Real\n\n```markdown\n# Fake\ntext ^fake-block\n```\n"
            "<!--\n# Comment Fake\ntext ^comment-fake\n-->\n",
            encoding="utf-8",
        )
        sources = {
            "schema": SOURCE_SCHEMA,
            "generated_at": "2026-07-11T00:00:00Z",
            "sources": {},
        }
        for anchor in ("Fake", "^fake-block", "Comment Fake", "^comment-fake"):
            claim = {
                "text": "Anchor claim.",
                "location": {"path": "wiki/A.md", "anchor": anchor},
                "risk": "normal",
                "assessment": "unsupported",
                "confidence": "low",
                "evidence": [],
                "reviewed_at": "2026-07-11",
            }
            claims = {
                "schema": CLAIM_SCHEMA,
                "generated_at": "2026-07-11T00:00:00Z",
                "claims": {"clm-anchor": claim},
            }
            errors = validate_claim_ledger(
                claims, sources, as_of=date(2026, 7, 11), vault_root=vault
            )
            assert any(
                "anchor does not exist" in error["message"] for error in errors
            ), anchor


def test_transaction_rejects_invalid_provenance_pair() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        source_path = "wiki/meta/ledgers/source-ledger.json"
        claim_path = "wiki/meta/ledgers/claim-ledger.json"
        source = {
            "schema": SOURCE_SCHEMA,
            "generated_at": "2026-07-11T00:00:00Z",
            "sources": {},
        }
        claims = {
            "schema": CLAIM_SCHEMA,
            "generated_at": "2026-07-11T00:00:00Z",
            "claims": {
                "clm-invalid": {
                    "text": "Unsupported acceptance.",
                    "risk": "normal",
                    "assessment": "accepted",
                    "confidence": "high",
                    "evidence": [],
                }
            },
        }
        operation = {
            "schema": BUNDLE_SCHEMA,
            "operation_id": "invalid-ledgers",
            "operation_type": "migration",
            "expected_hashes": {source_path: None, claim_path: None},
            "writes": [
                {
                    "path": source_path,
                    "mode": "create",
                    "content": json.dumps(source),
                },
                {
                    "path": claim_path,
                    "mode": "create",
                    "content": json.dumps(claims),
                },
            ],
        }
        try:
            apply_bundle(vault, operation)
        except TransactionValidationError as exc:
            assert exc.code == "INVALID_PROVENANCE_LEDGER"
        else:
            raise AssertionError("invalid accepted claims must not be applied")
        assert not (vault / source_path).exists()
        assert not (vault / claim_path).exists()


def test_transaction_rejects_duplicate_provenance_json_keys() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        source_path = "wiki/meta/ledgers/source-ledger.json"
        duplicate = (
            '{"schema":"claude-obsidian.source-ledger.v1",'
            '"generated_at":"2026-07-11T00:00:00Z",'
            '"sources":{"src-a":{},"src-a":{}}}'
        )
        operation = {
            "schema": BUNDLE_SCHEMA,
            "operation_id": "duplicate-provenance-keys",
            "operation_type": "migration",
            "expected_hashes": {source_path: None},
            "writes": [{"path": source_path, "mode": "create", "content": duplicate}],
        }
        try:
            apply_bundle(vault, operation)
        except TransactionValidationError as exc:
            assert exc.code == "INVALID_JSON"
            assert "duplicate JSON object key" in str(exc)
        else:
            raise AssertionError("duplicate provenance keys must not be applied")
        assert not (vault / source_path).exists()


def test_transaction_treats_json_null_source_ledger_as_present() -> None:
    source_path = "wiki/meta/ledgers/source-ledger.json"
    claim_path = "wiki/meta/ledgers/claim-ledger.json"
    claims = json.dumps(
        {"schema": CLAIM_SCHEMA, "generated_at": "2026-07-11T00:00:00Z", "claims": {}}
    )

    def rejected(vault: Path, operation: dict) -> str:
        try:
            inspect_bundle(vault, operation)
        except TransactionValidationError as exc:
            assert exc.code == "INVALID_PROVENANCE_LEDGER", (exc.code, str(exc))
            return str(exc)
        raise AssertionError("a JSON null source ledger must be rejected")

    # A source ledger on disk that parses to JSON null exists; it is not
    # missing, so it gets the root-type error and never "required".
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        (vault / source_path).write_text("null", encoding="utf-8")
        message = rejected(
            vault,
            {
                "schema": BUNDLE_SCHEMA,
                "operation_id": "null-source-on-disk",
                "operation_type": "migration",
                "expected_hashes": {claim_path: None},
                "writes": [{"path": claim_path, "mode": "create", "content": claims}],
            },
        )
        assert f"{source_path}: ledger root must be an object" in message, message
        assert "required" not in message, message
        assert not (vault / claim_path).exists()

    # A planned source write whose content is JSON null is rejected too.
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        message = rejected(
            vault,
            {
                "schema": BUNDLE_SCHEMA,
                "operation_id": "null-source-write",
                "operation_type": "migration",
                "expected_hashes": {source_path: None},
                "writes": [{"path": source_path, "mode": "create", "content": "null"}],
            },
        )
        assert f"{source_path}: ledger root must be an object" in message, message
        assert not (vault / source_path).exists()

    # The claim ledger follows the same rule: JSON null is not "absent".
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        source = json.dumps(
            {"schema": SOURCE_SCHEMA, "generated_at": "2026-07-11T00:00:00Z", "sources": {}}
        )
        message = rejected(
            vault,
            {
                "schema": BUNDLE_SCHEMA,
                "operation_id": "null-claim-write",
                "operation_type": "migration",
                "expected_hashes": {source_path: None, claim_path: None},
                "writes": [
                    {"path": source_path, "mode": "create", "content": source},
                    {"path": claim_path, "mode": "create", "content": "null"},
                ],
            },
        )
        assert f"{claim_path}: ledger root must be an object" in message, message
        assert not (vault / claim_path).exists()

    # A source ledger that is genuinely absent is still reported as required.
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        message = rejected(
            vault,
            {
                "schema": BUNDLE_SCHEMA,
                "operation_id": "absent-source",
                "operation_type": "migration",
                "expected_hashes": {claim_path: None},
                "writes": [{"path": claim_path, "mode": "create", "content": claims}],
            },
        )
        assert (
            f"{source_path}: source ledger is required when a claim ledger exists"
            in message
        ), message


def test_non_scalar_url_text_is_a_validation_error_not_a_crash() -> None:
    locator = json.loads('"https://example.com/\\ud800"')
    source_id = stable_source_id("url", locator, None)
    source = {
        "origin": {"kind": "url", "locator": locator},
        "content_kind": "webpage",
        "title": "Invalid Unicode source",
        "authority": "official",
        "content_sha256": None,
        "ingested_at": None,
        "retrieved_at": "2026-07-01",
        "refresh_due": "2027-01-01",
        "review_status": "active",
        "independence_key": None,
        "pages": [],
        "supersedes": None,
    }
    ledger = {
        "schema": SOURCE_SCHEMA,
        "generated_at": "2026-07-11T00:00:00Z",
        "sources": {source_id: source},
    }
    errors = validate_source_ledger(ledger, as_of=date(2026, 7, 11))
    assert any("Unicode scalar values" in error["message"] for error in errors)

    source["content_sha256"] = json.loads('"' + "\\ud800" * 64 + '"')
    errors = validate_source_ledger(ledger, as_of=date(2026, 7, 11))
    assert any("64-character SHA-256" in error["message"] for error in errors)


def test_optional_provenance_fields_are_strictly_typed() -> None:
    locator = "https://example.com/source"
    source_id = stable_source_id("url", locator, None)
    source = {
        "origin": {"kind": "url", "locator": locator},
        "content_kind": "webpage",
        "title": "Source",
        "authority": "official",
        "content_sha256": None,
        "ingested_at": None,
        "retrieved_at": "2026-07-01",
        "refresh_due": "2027-01-01",
        "review_status": "active",
        "independence_key": None,
        "pages": [],
        "supersedes": {"not": "an ID"},
    }
    sources = {
        "schema": SOURCE_SCHEMA,
        "generated_at": "2026-07-11T00:00:00Z",
        "sources": {source_id: source},
    }
    errors = validate_source_ledger(sources, as_of=date(2026, 7, 11))
    assert any(error["path"].endswith(".supersedes") for error in errors)
    source["supersedes"] = None
    source["title"] = json.loads('"\\ud800"')
    errors = validate_source_ledger(sources, as_of=date(2026, 7, 11))
    assert any(error["path"].endswith(".title") for error in errors)
    source["title"] = "Source"

    claim = {
        "text": "Contested claim.",
        "location": {"path": "wiki/A.md", "anchor": None},
        "risk": "normal",
        "assessment": "contested",
        "confidence": "unknown",
        "evidence": [],
        "reviewed_at": True,
        "supersedes": ["clm-old"],
        "notes": {"not": "text"},
    }
    claims = {
        "schema": CLAIM_SCHEMA,
        "generated_at": "2026-07-11T00:00:00Z",
        "claims": {"clm-strict": claim},
    }
    errors = validate_claim_ledger(claims, sources, as_of=date(2026, 7, 11))
    paths = {error["path"] for error in errors}
    assert "claims.clm-strict.reviewed_at" in paths
    assert "claims.clm-strict.supersedes" in paths
    assert "claims.clm-strict.notes" in paths
    assert any("contested claims need" in error["message"] for error in errors)

    second_locator = "https://other.example/source"
    second_id = stable_source_id("url", second_locator, None)
    second = dict(source)
    second["origin"] = {"kind": "url", "locator": second_locator}
    sources["sources"][second_id] = second
    non_scalar = json.loads('"\\ud800"')
    accepted = {
        "text": "Accepted claim.",
        "location": {"path": "wiki/A.md", "anchor": None},
        "risk": "normal",
        "assessment": "accepted",
        "confidence": "high",
        "evidence": [
            {"source_id": source_id, "relation": "supports", "locator": None},
            {"source_id": second_id, "relation": "contradicts", "locator": None},
        ],
        "reviewed_at": "2026-07-11",
        "supersedes": None,
        "notes": non_scalar,
    }
    claims["claims"] = {"clm-strict": accepted}
    errors = validate_claim_ledger(claims, sources, as_of=date(2026, 7, 11))
    assert any(error["path"].endswith(".notes") for error in errors)
    assert any("contradictory evidence" in error["message"] for error in errors)

    accepted["notes"] = None
    accepted["text"] = non_scalar
    accepted["location"]["anchor"] = non_scalar
    accepted["evidence"][0]["locator"] = non_scalar
    errors = validate_claim_ledger(claims, sources, as_of=date(2026, 7, 11))
    paths = {error["path"] for error in errors}
    assert "claims.clm-strict.text" in paths
    assert "claims.clm-strict.location.anchor" in paths
    assert "claims.clm-strict.evidence.0.locator" in paths


def test_datetime_audit_inputs_are_rejected_explicitly() -> None:
    sources = {
        "schema": SOURCE_SCHEMA,
        "generated_at": "2026-07-11T00:00:00Z",
        "sources": {},
    }
    claims = {
        "schema": CLAIM_SCHEMA,
        "generated_at": "2026-07-11T00:00:00Z",
        "claims": {},
    }
    audit_datetime = datetime(2026, 7, 11)
    for callback in (
        lambda: validate_source_ledger(sources, as_of=audit_datetime),
        lambda: validate_claim_ledger(claims, sources, as_of=audit_datetime),
        lambda: source_is_stale({}, as_of=audit_datetime),
    ):
        try:
            callback()
        except ValueError as exc:
            assert "date object" in str(exc)
        else:
            raise AssertionError("datetime audit input must be rejected")


def main() -> None:
    test_canonical_ledger_capacity_is_symmetric_and_legacy_is_recoverable()
    test_stable_source_ids()
    test_migration_preserves_manifest_and_is_idempotent()
    test_migration_preserves_unresolved_legacy_batch_as_manual_source()
    test_migration_accepts_more_read_preconditions_than_writes()
    test_migration_plan_changes_if_batch_locator_appears_before_apply()
    test_migration_original_plan_rejects_unsafe_locator_state_changes()
    test_migration_original_plan_rejects_uninspectable_locator()
    test_migration_locked_recheck_rolls_back_and_allows_clean_retry()
    test_migration_missing_fallback_never_masks_unsafe_existing_nodes()
    test_migration_rejects_non_nfc_file_aliases_portably()
    test_migration_never_reads_a_symlinked_legacy_manifest()
    test_migration_rejects_malformed_existing_canonical_ledgers()
    test_migration_rejects_non_object_or_lossy_legacy_manifest_records()
    test_migration_rejects_non_scalar_legacy_paths_without_crashing()
    test_migration_rejects_duplicate_json_object_keys()
    test_source_validation_and_staleness()
    test_claim_acceptance_requires_fresh_independent_support()
    test_missing_freshness_synthetic_sources_and_malformed_evidence_fail_closed()
    test_independence_cannot_override_duplicate_origin_or_content()
    test_independence_grouping_matches_all_pairs_oracle_and_is_order_independent()
    test_independence_grouping_has_linear_identity_scan_bound()
    test_claim_page_reads_and_anchor_parses_are_cached_per_exact_path()
    test_unindexed_anchor_page_is_a_validation_error_not_an_assertion()
    test_claim_page_failure_cache_preserves_paths_and_is_local_to_one_call()
    test_malformed_url_origins_never_count_as_evidence()
    test_active_file_source_must_exist_and_match_its_hash()
    test_atomic_ingest_validates_planned_raw_evidence()
    test_provenance_page_and_anchor_locations_must_resolve()
    test_temporal_identity_and_contradiction_rules_fail_closed()
    test_code_and_comment_examples_are_not_claim_anchors()
    test_transaction_rejects_invalid_provenance_pair()
    test_transaction_rejects_duplicate_provenance_json_keys()
    test_transaction_treats_json_null_source_ledger_as_present()
    test_non_scalar_url_text_is_a_validation_error_not_a_crash()
    test_optional_provenance_fields_are_strictly_typed()
    test_datetime_audit_inputs_are_rejected_explicitly()
    print("All ledger tests passed.")


def test_canonical_ledger_capacity_is_symmetric_and_legacy_is_recoverable() -> None:
    from claude_obsidian.ledgers import validate_existing_canonical_state

    limit = 16 * 1024 * 1024
    source_path = "wiki/meta/ledgers/source-ledger.json"
    claim_path = "wiki/meta/ledgers/claim-ledger.json"
    source = json.dumps({"schema": SOURCE_SCHEMA, "generated_at": "2026-07-11T00:00:00Z", "sources": {}})
    claims = json.dumps({"schema": CLAIM_SCHEMA, "generated_at": "2026-07-11T00:00:00Z", "claims": {}})

    def operation(identifier, values, expected=None):
        return {
            "schema": BUNDLE_SCHEMA, "operation_id": identifier, "operation_type": "ingest",
            "expected_hashes": expected or {path: None for path in values},
            "writes": [{"path": path, "mode": "replace" if expected else "create", "content": content} for path, content in values.items()],
        }

    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        boundary = source + " " * (limit - len(source.encode("utf-8")))
        apply_bundle(vault, operation("ledger-at-limit", {source_path: boundary}))
        assert validate_existing_canonical_state(vault)["sources"] == {}
        for values in (
            {source_path: boundary + " "},
            {claim_path: claims + " " * (limit + 1 - len(claims))},
            {source_path: boundary + " ", claim_path: claims},
        ):
            expected = {path: transaction_module.sha256_file(vault / path) if (vault / path).exists() else None for path in values}
            oversized = operation("ledger-too-large", values, expected)
            for write in oversized["writes"]:
                write["mode"] = "replace" if expected[write["path"]] else "create"
            try:
                inspect_bundle(vault, oversized)
            except TransactionValidationError as exc:
                assert exc.code == "LEDGER_CAPACITY_EXCEEDED", (exc.code, str(exc))
                assert str(limit) in str(exc) and str(limit + 1) in str(exc)
            else:
                raise AssertionError("oversized canonical ledger must fail preflight")

        # Old releases could commit oversized whitespace. Preserve exact bytes
        # and support a bounded reviewed replacement and its rollback.
        (vault / source_path).write_text(boundary + " ", encoding="utf-8")
        original = (vault / source_path).read_bytes()
        digest = transaction_module.sha256_file(vault / source_path)
        try:
            validate_existing_canonical_state(vault)
        except LedgerValidationError as exc:
            assert "capacity" in str(exc).lower() and str(limit) in str(exc)
        else:
            raise AssertionError("oversized existing ledger needs actionable diagnostics")
        try:
            inspect_bundle(vault, operation("unchanged-oversize-counterpart", {claim_path: claims}))
        except TransactionValidationError as exc:
            assert exc.code == "LEDGER_CAPACITY_EXCEEDED", (exc.code, str(exc))
        else:
            raise AssertionError("unchanged oversized counterpart must be detected")
        compact = operation("ledger-compact-rollback", {source_path: source}, {source_path: digest})
        try:
            apply_bundle(vault, compact, fail_after=1)
        except RuntimeError as exc:
            assert "injected failure" in str(exc)
        else:
            raise AssertionError("rollback injection must raise")
        assert (vault / source_path).read_bytes() == original
        apply_bundle(vault, compact)
        assert validate_existing_canonical_state(vault)["sources"] == {}


if __name__ == "__main__":
    main()
