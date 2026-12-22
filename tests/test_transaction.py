#!/usr/bin/env python3
"""Hermetic operation-level transaction tests."""

from __future__ import annotations

import hashlib
import json
import multiprocessing
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import claude_obsidian.transaction as transaction_module
from claude_obsidian.transaction import (
    BUNDLE_SCHEMA,
    MutationLock,
    TransactionConflict,
    TransactionError,
    TransactionRecoveryError,
    TransactionValidationError,
    apply_bundle,
    inspect_bundle,
    recover_incomplete,
    sha256_file,
)


def make_vault(root: Path) -> Path:
    root.mkdir(parents=True)
    (root / ".obsidian").mkdir()
    (root / "wiki").mkdir()
    (root / ".raw").mkdir()
    return root


def bundle(
    operation_id: str,
    writes: list[dict],
    expected: dict | None = None,
    *,
    operation_type: str = "generic",
) -> dict:
    preconditions = {write["path"]: None for write in writes}
    if expected is not None:
        preconditions.update(expected)
    return {
        "schema": BUNDLE_SCHEMA,
        "operation_id": operation_id,
        "operation_type": operation_type,
        "expected_hashes": preconditions,
        "writes": writes,
    }


def test_invalid_operation_types_fail_before_runtime_state() -> None:
    with tempfile.TemporaryDirectory() as directory:
        vault = make_vault(Path(directory) / "vault")
        for value in (None, [], {}, 1, True, "unknown"):
            operation = bundle("invalid-operation-type", [])
            operation["operation_type"] = value
            for action in (inspect_bundle, apply_bundle):
                try:
                    action(vault, operation)
                except TransactionValidationError as exc:
                    assert exc.code == "INVALID_OPERATION_TYPE"
                else:
                    raise AssertionError("invalid operation type must fail closed")
                assert not (vault / ".vault-meta").exists()
                assert not list((vault / "wiki").iterdir())


def test_apply_and_idempotent_result() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        operation = bundle(
            "create-two",
            [
                {"path": "wiki/A.md", "mode": "create", "content": "# A\n"},
                {"path": "wiki/B.md", "mode": "create", "content": "# B\n"},
            ],
        )
        result = apply_bundle(vault, operation)
        assert result["changed_paths"] == ["wiki/A.md", "wiki/B.md"]
        assert (vault / "wiki/A.md").read_text() == "# A\n"
        assert apply_bundle(vault, operation) == result


def test_failure_rolls_back_every_write() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        a = vault / "wiki/A.md"
        a.write_text("old\n", encoding="utf-8")
        before = sha256_file(a)
        try:
            apply_bundle(
                vault,
                bundle(
                    "rollback",
                    [
                        {"path": "wiki/A.md", "mode": "replace", "content": "new\n"},
                        {"path": "wiki/B.md", "mode": "create", "content": "new B\n"},
                    ],
                    {"wiki/A.md": before},
                ),
                fail_after=2,
            )
        except RuntimeError as exc:
            assert "injected failure" in str(exc)
        else:
            raise AssertionError("failure injection must raise")
        assert sha256_file(a) == before
        assert not (vault / "wiki/B.md").exists()
        journal = json.loads(
            (vault / ".vault-meta/transactions/rollback/journal.json").read_text()
        )
        assert journal["state"] == "rolled-back"


def test_rolled_back_operation_can_be_retried() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        operation = bundle(
            "retry-after-rollback",
            [
                {"path": "wiki/A.md", "mode": "create", "content": "# A\n"},
                {"path": "wiki/B.md", "mode": "create", "content": "# B\n"},
            ],
        )
        try:
            apply_bundle(vault, operation, fail_after=1)
        except RuntimeError:
            pass
        else:
            raise AssertionError("failure injection must roll back")
        assert not (vault / "wiki/A.md").exists()
        assert not (vault / "wiki/B.md").exists()

        result = apply_bundle(vault, operation)
        assert result["status"] == "complete"
        assert (vault / "wiki/A.md").read_text(encoding="utf-8") == "# A\n"
        assert (vault / "wiki/B.md").read_text(encoding="utf-8") == "# B\n"


def test_expected_hash_conflict_changes_nothing() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        target = vault / "wiki/A.md"
        target.write_text("current\n", encoding="utf-8")
        try:
            apply_bundle(
                vault,
                bundle(
                    "conflict",
                    [{"path": "wiki/A.md", "mode": "replace", "content": "new\n"}],
                    {"wiki/A.md": "0" * 64},
                ),
            )
        except TransactionConflict as exc:
            assert exc.code == "EXPECTED_HASH_MISMATCH"
        else:
            raise AssertionError("hash conflict must fail")
        assert target.read_text() == "current\n"


def test_read_preconditions_are_bound_into_plan_approval() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        original = bundle(
            "read-precondition-approval",
            [{"path": "wiki/A.md", "mode": "create", "content": "# A\n"}],
        )
        reviewed = inspect_bundle(vault, original)
        with_probe = json.loads(json.dumps(original))
        with_probe["read_preconditions"] = {".raw/reviewed-input": None}
        probed = inspect_bundle(vault, with_probe)
        assert reviewed["changed_paths"] == probed["changed_paths"]
        assert reviewed["hashes"] == probed["hashes"]
        assert reviewed["modes"] == probed["modes"]
        assert reviewed["approval_sha256"] != probed["approval_sha256"]
        try:
            apply_bundle(
                vault,
                with_probe,
                approved_plan_sha256=reviewed["approval_sha256"],
            )
        except TransactionValidationError as exc:
            assert exc.code == "PLAN_CHANGED"
        else:
            raise AssertionError("read preconditions must be approval-bound")
        assert not (vault / "wiki/A.md").exists()


def test_every_write_requires_a_canonical_precondition() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        target = vault / "wiki/A.md"
        target.write_text("current\n", encoding="utf-8")
        missing = {
            "schema": BUNDLE_SCHEMA,
            "operation_id": "missing-precondition",
            "operation_type": "generic",
            "expected_hashes": {},
            "writes": [{"path": "wiki/A.md", "mode": "replace", "content": "new\n"}],
        }
        try:
            apply_bundle(vault, missing)
        except TransactionValidationError as exc:
            assert exc.code == "MISSING_EXPECTED_HASH"
        else:
            raise AssertionError("a missing write precondition must fail")
        assert target.read_text(encoding="utf-8") == "current\n"

        noncanonical = bundle(
            "noncanonical-precondition",
            [{"path": "wiki/A.md", "mode": "replace", "content": "new\n"}],
            {"wiki/A.md": sha256_file(target)},
        )
        noncanonical["expected_hashes"] = {"wiki/./A.md": sha256_file(target)}
        try:
            inspect_bundle(vault, noncanonical)
        except TransactionValidationError as exc:
            assert exc.code == "NONCANONICAL_WRITE_PATH"
        else:
            raise AssertionError("noncanonical expected paths must fail")

        alias = bundle(
            "noncanonical-write",
            [{"path": "wiki/../.raw/source.md", "mode": "create", "content": "one"}],
        )
        try:
            inspect_bundle(vault, alias)
        except TransactionValidationError as exc:
            assert exc.code == "INVALID_WRITE_PATH"
        else:
            raise AssertionError("noncanonical write aliases must fail")

        for unsafe_id in (".", "..", "../outside", "/absolute"):
            unsafe = bundle(
                unsafe_id,
                [{"path": "wiki/unsafe.md", "mode": "create", "content": "unsafe\n"}],
            )
            try:
                inspect_bundle(vault, unsafe)
            except TransactionValidationError as exc:
                assert exc.code == "INVALID_OPERATION_ID"
            else:
                raise AssertionError(f"unsafe operation ID must fail: {unsafe_id}")


def test_paths_require_nfc_and_file_bundles_reject_duplicate_json_keys() -> None:
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        vault = make_vault(base / "vault")
        nfd_path = "wiki/Cafe\u0301.md"
        operation = bundle(
            "nfd-alias",
            [{"path": nfd_path, "mode": "create", "content": "# Alias\n"}],
        )
        try:
            inspect_bundle(vault, operation)
        except TransactionValidationError as exc:
            assert exc.code == "NONCANONICAL_UNICODE_PATH"
        else:
            raise AssertionError("NFD paths must fail before filesystem aliasing")
        assert not (vault / nfd_path).exists()

        nfc_path = "wiki/Caf\u00e9.md"
        valid = bundle(
            "nfc-path",
            [{"path": nfc_path, "mode": "create", "content": "# Canonical\n"}],
        )
        assert inspect_bundle(vault, valid)["changed_paths"] == [nfc_path]

        folded_collision = bundle(
            "post-casefold-unicode-collision",
            [
                {"path": "wiki/Ś.md", "mode": "create", "content": "# One\n"},
                {"path": "wiki/ſ́.md", "mode": "create", "content": "# Two\n"},
            ],
        )
        try:
            inspect_bundle(vault, folded_collision)
        except TransactionValidationError as exc:
            assert exc.code == "CASEFOLD_PATH_COLLISION"
        else:
            raise AssertionError("post-casefold canonical aliases must collide")

        overlong_path = "wiki/" + "/".join(["a" * 200] * 6) + ".md"
        try:
            inspect_bundle(
                vault,
                bundle(
                    "overlong-portable-path",
                    [{"path": overlong_path, "mode": "create", "content": ""}],
                ),
            )
        except TransactionValidationError as exc:
            assert exc.code == "WRITE_PATH_TOO_LONG"
        else:
            raise AssertionError("transaction paths must fit the portability envelope")

        bundle_path = base / "ambiguous.json"
        bundle_path.write_text(
            "{"
            '"schema":"claude-obsidian.transaction.v1",'
            '"operation_id":"duplicate-json",'
            '"operation_type":"generic",'
            '"expected_hashes":{"wiki/A.md":null},'
            '"writes":[{"path":"wiki/A.md","mode":"create",'
            '"content":"# Benign\\n","content":"# Replaced\\n"}]}',
            encoding="utf-8",
        )
        try:
            inspect_bundle(vault, bundle_path)
        except TransactionValidationError as exc:
            assert exc.code == "INVALID_BUNDLE"
            assert "duplicate JSON object key" in str(exc)
        else:
            raise AssertionError("duplicate bundle keys must fail closed")

        nonfinite_path = base / "nonfinite.json"
        for number in ("NaN", "1e999"):
            nonfinite_path.write_text(
                f'{{"schema":{number},"operation_id":"nonfinite"}}', encoding="utf-8"
            )
            try:
                inspect_bundle(vault, nonfinite_path)
            except TransactionValidationError as exc:
                assert exc.code == "INVALID_BUNDLE"
            else:
                raise AssertionError("non-finite JSON numbers must fail closed")

        for number in (float("nan"), float("inf"), float("-inf")):
            mapped = bundle(
                "mapped-nonfinite",
                [{"path": "wiki/mapped.md", "mode": "create", "content": "x\n"}],
            )
            mapped["metadata"] = {"number": number}
            try:
                inspect_bundle(vault, mapped)
            except TransactionValidationError as exc:
                assert exc.code == "INVALID_BUNDLE"
            else:
                raise AssertionError(
                    "Mapping bundles must stay in the finite JSON domain"
                )


def test_mapping_bundle_is_a_deep_snapshot_before_hash_and_apply() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        operation = bundle(
            "mapping-snapshot",
            [{"path": "wiki/snapshot.md", "mode": "create", "content": "reviewed\n"}],
        )
        original_hash = transaction_module._canonical_json_hash
        calls = 0

        def mutate_caller_after_hash(value: object) -> str:
            nonlocal calls
            result = original_hash(value)
            calls += 1
            if calls == 1:
                operation["writes"][0]["content"] = "caller mutation\n"
            return result

        transaction_module._canonical_json_hash = mutate_caller_after_hash
        try:
            apply_bundle(vault, operation)
        finally:
            transaction_module._canonical_json_hash = original_hash
        assert (vault / "wiki/snapshot.md").read_text(encoding="utf-8") == "reviewed\n"


def test_bundle_files_are_bounded_regular_and_no_follow() -> None:
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        vault = make_vault(base / "vault")
        operation = bundle(
            "external-bundle",
            [{"path": "wiki/External.md", "mode": "create", "content": "# External\n"}],
        )
        regular = base / "bundle.json"
        regular.write_text(json.dumps(operation), encoding="utf-8")
        assert inspect_bundle(vault, regular)["valid"] is True

        symlink = base / "bundle-link.json"
        symlink.symlink_to(regular)
        for unsafe in (symlink, base):
            try:
                inspect_bundle(vault, unsafe)
            except TransactionValidationError as exc:
                assert exc.code == "INVALID_BUNDLE"
            else:
                raise AssertionError(f"nonregular bundle input must fail: {unsafe}")

        if hasattr(os, "mkfifo"):
            fifo = base / "bundle.fifo"
            os.mkfifo(fifo)
            try:
                inspect_bundle(vault, fifo)
            except TransactionValidationError as exc:
                assert exc.code == "INVALID_BUNDLE"
            else:
                raise AssertionError("FIFO bundle must fail without blocking")

        original_limit = transaction_module.MAX_TRANSACTION_BUNDLE_BYTES
        try:
            transaction_module.MAX_TRANSACTION_BUNDLE_BYTES = 128
            oversized = base / "oversized.json"
            oversized.write_bytes(b"{" + b" " * 128 + b"}")
            try:
                inspect_bundle(vault, oversized)
            except TransactionValidationError as exc:
                assert exc.code == "INVALID_BUNDLE"
                assert "limit" in str(exc)
            else:
                raise AssertionError("oversized bundle input must fail")
        finally:
            transaction_module.MAX_TRANSACTION_BUNDLE_BYTES = original_limit


def test_write_cardinality_and_runtime_json_share_one_recovery_envelope() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        too_many = [
            {"path": f"wiki/Batch-{index:04d}.md", "mode": "create", "content": ""}
            for index in range(transaction_module.MAX_TRANSACTION_WRITES + 1)
        ]
        try:
            inspect_bundle(vault, bundle("too-many-writes", too_many))
        except TransactionValidationError as exc:
            assert exc.code == "TRANSACTION_WRITE_LIMIT"
        else:
            raise AssertionError("write cardinality must be bounded before journaling")
        assert not (vault / ".vault-meta").exists()

    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        original_writes = transaction_module.MAX_TRANSACTION_WRITES
        original_runtime = transaction_module.MAX_TRANSACTION_RUNTIME_JSON_BYTES
        try:
            transaction_module.MAX_TRANSACTION_WRITES = 4
            transaction_module.MAX_TRANSACTION_RUNTIME_JSON_BYTES = 16 * 1024
            writes = [
                {"path": f"wiki/Recover-{index}.md", "mode": "create", "content": ""}
                for index in range(4)
            ]
            operation = bundle("bounded-cardinality-recovery", writes)
            try:
                apply_bundle(vault, operation, fail_after=2)
            except RuntimeError:
                pass
            else:
                raise AssertionError("injected failure must exercise rollback")
            journal_path = (
                vault
                / ".vault-meta/transactions/bounded-cardinality-recovery/journal.json"
            )
            assert (
                journal_path.stat().st_size
                <= transaction_module.MAX_TRANSACTION_RUNTIME_JSON_BYTES
            )
            assert (
                json.loads(journal_path.read_text(encoding="utf-8"))["state"]
                == "rolled-back"
            )
            assert apply_bundle(vault, operation)["status"] == "complete"
        finally:
            transaction_module.MAX_TRANSACTION_WRITES = original_writes
            transaction_module.MAX_TRANSACTION_RUNTIME_JSON_BYTES = original_runtime

    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        original_runtime = transaction_module.MAX_TRANSACTION_RUNTIME_JSON_BYTES
        original_bundle = transaction_module.MAX_TRANSACTION_BUNDLE_BYTES
        try:
            transaction_module.MAX_TRANSACTION_RUNTIME_JSON_BYTES = 2 * 1024
            transaction_module.MAX_TRANSACTION_BUNDLE_BYTES = 16 * 1024
            operation = bundle(
                "bundle-runtime-envelope",
                [
                    {
                        "path": "wiki/Large-inline.md",
                        "mode": "create",
                        "content": "# Bound bundle\n" + "x" * 4096,
                    }
                ],
            )
            encoded = transaction_module._json_bytes(operation)
            assert len(encoded) > transaction_module.MAX_TRANSACTION_RUNTIME_JSON_BYTES
            assert len(encoded) <= transaction_module.MAX_TRANSACTION_BUNDLE_BYTES
            assert apply_bundle(vault, operation)["status"] == "complete"
            runtime = vault / ".vault-meta/transactions/bundle-runtime-envelope"
            assert (runtime / "bundle.json").stat().st_size > 2 * 1024
            assert (runtime / "journal.json").stat().st_size <= 2 * 1024
            assert (runtime / "changed-paths.json").stat().st_size <= 2 * 1024
        finally:
            transaction_module.MAX_TRANSACTION_RUNTIME_JSON_BYTES = original_runtime
            transaction_module.MAX_TRANSACTION_BUNDLE_BYTES = original_bundle

    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        original_runtime = transaction_module.MAX_TRANSACTION_RUNTIME_JSON_BYTES
        try:
            transaction_module.MAX_TRANSACTION_RUNTIME_JSON_BYTES = 512
            rejected = bundle(
                "journal-preflight-reject",
                [{"path": "wiki/Preflight.md", "mode": "create", "content": ""}],
            )
            try:
                apply_bundle(vault, rejected)
            except TransactionValidationError as exc:
                assert exc.code == "TRANSACTION_RUNTIME_STATE_TOO_LARGE"
            else:
                raise AssertionError("journal envelope must be proven before mutation")
            assert not (vault / "wiki/Preflight.md").exists()
            assert not (
                vault / ".vault-meta/transactions/journal-preflight-reject"
            ).exists()
        finally:
            transaction_module.MAX_TRANSACTION_RUNTIME_JSON_BYTES = original_runtime


def test_runtime_symlinks_and_reserved_lock_descendants_fail_closed() -> None:
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        vault = make_vault(base / "vault")
        outside = base / "outside"
        outside.mkdir()
        (vault / ".vault-meta").symlink_to(outside, target_is_directory=True)
        operation = bundle(
            "meta-escape", [{"path": "wiki/A.md", "mode": "create", "content": "# A\n"}]
        )
        try:
            apply_bundle(vault, operation)
        except TransactionValidationError as exc:
            assert exc.code in {"PATH_OUTSIDE_VAULT", "SYMLINK_WRITE_PATH"}
        else:
            raise AssertionError("symlinked runtime metadata must fail")
        assert list(outside.iterdir()) == []
        assert not (vault / "wiki/A.md").exists()

    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        reserved = bundle(
            "reserved-lock-child",
            [
                {
                    "path": ".vault-meta/mutation.lock/extra",
                    "mode": "create",
                    "content": "bad\n",
                }
            ],
        )
        try:
            apply_bundle(vault, reserved)
        except TransactionValidationError as exc:
            assert exc.code == "RESERVED_WRITE_PATH"
        else:
            raise AssertionError("lock namespace descendants must be reserved")


def test_all_runtime_lock_cache_and_temp_paths_are_reserved() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        protected = (
            ".vault-meta/.address.lock",
            ".vault-meta/.address.lock.d/owner",
            ".vault-meta/.bm25.lock",
            ".vault-meta/.embed-cache.lock",
            ".vault-meta/.tiling.lock",
            ".vault-meta/.transport.json.tmp.ABC123",
            ".vault-meta/.wiki-lock.meta",
            ".vault-meta/.wiki-lock.meta.d/owner",
            ".vault-meta/embed-cache.123.tmp",
            ".vault-meta/tiling-cache.json",
            ".vault-meta/tiling-cache.123.tmp",
            ".vault-meta/transport.123.tmp",
        )
        for index, relative in enumerate(protected):
            operation = bundle(
                f"reserved-runtime-{index}",
                [{"path": relative, "mode": "create", "content": "blocked\n"}],
            )
            try:
                inspect_bundle(vault, operation)
            except TransactionValidationError as exc:
                assert exc.code == "RESERVED_WRITE_PATH", (relative, exc.code)
            else:
                raise AssertionError(f"runtime-owned path must be reserved: {relative}")


def test_product_runtime_and_declared_operation_scopes_are_enforced() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        (vault / ".git").mkdir()
        git_config = vault / ".git/config"
        git_config.write_text("[core]\n", encoding="utf-8")
        cases = (
            (
                bundle(
                    "git-internals",
                    [
                        {
                            "path": ".git/config",
                            "mode": "replace",
                            "content": "changed\n",
                        }
                    ],
                    {".git/config": sha256_file(git_config)},
                ),
                "RESERVED_WRITE_PATH",
            ),
            (
                bundle(
                    "capture-runtime",
                    [
                        {
                            "path": ".vault-meta/capture/queue.json",
                            "mode": "create",
                            "content": "{}\n",
                        }
                    ],
                ),
                "RESERVED_WRITE_PATH",
            ),
            (
                {
                    **bundle(
                        "save-outside-wiki",
                        [
                            {
                                "path": ".obsidian/app.json",
                                "mode": "create",
                                "content": "{}\n",
                            }
                        ],
                    ),
                    "operation_type": "save",
                },
                "WRITE_SCOPE_VIOLATION",
            ),
            (
                {
                    **bundle(
                        "configuration-outside-mode",
                        [
                            {
                                "path": "wiki/config.json",
                                "mode": "create",
                                "content": "{}\n",
                            }
                        ],
                    ),
                    "operation_type": "configuration",
                },
                "WRITE_SCOPE_VIOLATION",
            ),
            (
                {
                    **bundle(
                        "base-outside-wiki",
                        [
                            {
                                "path": ".obsidian/dashboard.base",
                                "mode": "create",
                                "content": "views: []\n",
                            }
                        ],
                    ),
                    "operation_type": "base",
                },
                "WRITE_SCOPE_VIOLATION",
            ),
        )
        for operation, expected_code in cases:
            try:
                inspect_bundle(vault, operation)
            except TransactionValidationError as exc:
                assert exc.code == expected_code, (exc.code, str(exc))
            else:
                raise AssertionError(f"expected {expected_code}")
        assert git_config.read_text(encoding="utf-8") == "[core]\n"
        assert not (vault / ".vault-meta").exists()
        assert not (vault / ".obsidian/app.json").exists()

        configuration = {
            **bundle(
                "valid-configuration",
                [
                    {
                        "path": ".vault-meta/mode.json",
                        "mode": "create",
                        "content": '{"mode":"generic"}\n',
                    }
                ],
            ),
            "operation_type": "configuration",
        }
        base_operation = {
            **bundle(
                "valid-base",
                [
                    {
                        "path": "wiki/bases/dashboard.base",
                        "mode": "create",
                        "content": "views: []\n",
                    }
                ],
            ),
            "operation_type": "base",
        }
        assert inspect_bundle(vault, configuration)["valid"] is True
        assert inspect_bundle(vault, base_operation)["valid"] is True


def test_operation_types_enforce_least_privilege_path_contracts() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        (vault / ".raw/.manifest.json").write_text(
            json.dumps({"version": 1, "sources": {}, "address_map": {}}),
            encoding="utf-8",
        )
        manifest_hash = sha256_file(vault / ".raw/.manifest.json")
        cases = (
            (
                bundle(
                    "canvas-manifest",
                    [
                        {
                            "path": ".raw/.manifest.json",
                            "mode": "replace",
                            "content": "{}\n",
                        }
                    ],
                    {".raw/.manifest.json": manifest_hash},
                    operation_type="canvas",
                ),
                "MANAGED_METADATA_COLLISION",
            ),
            (
                bundle(
                    "canvas-note",
                    [
                        {
                            "path": "wiki/sources/NotACanvas.md",
                            "mode": "create",
                            "content": "# no\n",
                        }
                    ],
                    operation_type="canvas",
                ),
                "WRITE_SCOPE_VIOLATION",
            ),
            (
                bundle(
                    "base-note",
                    [
                        {
                            "path": "wiki/concepts/NotABase.md",
                            "mode": "create",
                            "content": "# no\n",
                        }
                    ],
                    operation_type="base",
                ),
                "WRITE_SCOPE_VIOLATION",
            ),
            (
                bundle(
                    "fold-note",
                    [
                        {
                            "path": "wiki/concepts/NotAFold.md",
                            "mode": "create",
                            "content": "# no\n",
                        }
                    ],
                    operation_type="fold",
                ),
                "WRITE_SCOPE_VIOLATION",
            ),
            (
                bundle(
                    "generic-raw",
                    [
                        {
                            "path": ".raw/source.md",
                            "mode": "create",
                            "content": "source\n",
                        }
                    ],
                ),
                "WRITE_SCOPE_VIOLATION",
            ),
            (
                {
                    **bundle(
                        "save-managed-request",
                        [
                            {
                                "path": "wiki/Page.md",
                                "mode": "create",
                                "content": "# Page\n",
                            }
                        ],
                        operation_type="save",
                    ),
                    "address_requests": [{"path": "wiki/Page.md", "prefix": "c"}],
                },
                "MANAGED_REQUEST_SCOPE_VIOLATION",
            ),
            (
                bundle(
                    "setup-arbitrary-root",
                    [
                        {
                            "path": "arbitrary-root.txt",
                            "mode": "create",
                            "content": "no\n",
                        }
                    ],
                    operation_type="setup",
                ),
                "WRITE_SCOPE_VIOLATION",
            ),
            (
                bundle(
                    "migration-unscoped-plugin",
                    [
                        {
                            "path": ".obsidian/plugins/unscoped/main.js",
                            "mode": "create",
                            "content": "no\n",
                        }
                    ],
                    operation_type="migration",
                ),
                "WRITE_SCOPE_VIOLATION",
            ),
            (
                bundle(
                    "setup-unscoped-wiki",
                    [
                        {
                            "path": "wiki/arbitrary.md",
                            "mode": "create",
                            "content": "# no\n",
                        }
                    ],
                    operation_type="setup",
                ),
                "WRITE_SCOPE_VIOLATION",
            ),
            (
                bundle(
                    "migration-unscoped-meta",
                    [
                        {
                            "path": ".vault-meta/arbitrary.json",
                            "mode": "create",
                            "content": "{}\n",
                        }
                    ],
                    operation_type="migration",
                ),
                "WRITE_SCOPE_VIOLATION",
            ),
        )
        for operation, expected_code in cases:
            try:
                inspect_bundle(vault, operation)
            except TransactionValidationError as exc:
                assert exc.code == expected_code, (expected_code, exc.code, str(exc))
            else:
                raise AssertionError(
                    f"operation scope should reject {operation['operation_id']}"
                )

        (vault / "wiki/index.md").write_text("# Index\n", encoding="utf-8")
        (vault / "wiki/log.md").write_text("# Log\n", encoding="utf-8")
        fold = bundle(
            "valid-fold",
            [
                {
                    "path": "wiki/folds/fold-k1-from-a-to-b-n2.md",
                    "mode": "create",
                    "content": "# Fold\n",
                },
                {
                    "path": "wiki/index.md",
                    "mode": "replace",
                    "content": "# Index\n- Fold\n",
                },
                {
                    "path": "wiki/log.md",
                    "mode": "replace",
                    "content": "# Log\n- Fold\n",
                },
            ],
            {
                "wiki/index.md": sha256_file(vault / "wiki/index.md"),
                "wiki/log.md": sha256_file(vault / "wiki/log.md"),
            },
            operation_type="fold",
        )
        assert inspect_bundle(vault, fold)["valid"] is True

        incomplete_fold = dict(fold)
        incomplete_fold["operation_id"] = "incomplete-fold"
        incomplete_fold["writes"] = fold["writes"][:1]
        incomplete_fold["expected_hashes"] = {
            "wiki/folds/fold-k1-from-a-to-b-n2.md": None
        }
        try:
            inspect_bundle(vault, incomplete_fold)
        except TransactionValidationError as exc:
            assert exc.code == "WRITE_SCOPE_VIOLATION"
        else:
            raise AssertionError("fold must couple the fold page, index, and log")


def test_canvas_catalog_avoids_wiki_index_basename() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        catalog = bundle(
            "canvas-catalog",
            [
                {
                    "path": "wiki/canvases/_index.md",
                    "mode": "create",
                    "content": "# Canvases\n",
                }
            ],
            operation_type="canvas",
        )
        assert inspect_bundle(vault, catalog)["valid"] is True

        legacy = bundle(
            "canvas-legacy-catalog",
            [
                {
                    "path": "wiki/canvases/index.md",
                    "mode": "create",
                    "content": "# Canvases\n",
                }
            ],
            operation_type="canvas",
        )
        try:
            inspect_bundle(vault, legacy)
        except TransactionValidationError as exc:
            assert exc.code == "WRITE_SCOPE_VIOLATION"
        else:
            raise AssertionError("canvas catalog must not shadow wiki/index.md")

        # Vaults keep completed journals that wrote the legacy catalog; they
        # must still validate, or every later apply fails with CORRUPT_JOURNAL.
        transaction_module._validate_operation_write_scope(
            "canvas",
            "wiki/canvases/index.md",
            write_mode="create",
            journal_replay=True,
        )


def test_legacy_canvas_catalog_journals_stay_recoverable() -> None:
    # A completed journal from a release that wrote the legacy catalog must
    # not make every later apply fail with CORRUPT_JOURNAL.
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        legacy_catalog = bundle(
            "canvas-legacy-release",
            [
                {
                    "path": "wiki/canvases/index.md",
                    "mode": "create",
                    "content": "# Canvases\n",
                }
            ],
            operation_type="canvas",
        )
        current = transaction_module._CANVAS_CATALOG_PATH
        transaction_module._CANVAS_CATALOG_PATH = "wiki/canvases/index.md"
        try:
            apply_bundle(vault, legacy_catalog)
        finally:
            transaction_module._CANVAS_CATALOG_PATH = current

        result = apply_bundle(
            vault,
            bundle(
                "canvas-after-legacy",
                [
                    {
                        "path": "wiki/canvases/_index.md",
                        "mode": "create",
                        "content": "# Canvases\n",
                    }
                ],
                operation_type="canvas",
            ),
        )
        assert result["changed_paths"] == ["wiki/canvases/_index.md"]

    # An interrupted legacy journal must still roll back.
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        catalog = vault / "wiki/canvases/index.md"
        catalog.parent.mkdir()
        catalog.write_text("old\n")
        tx = vault / ".vault-meta/transactions/canvas-legacy-crashed"
        backups = tx / "backups"
        backups.mkdir(parents=True)
        (backups / "0000.original").write_text("old\n")
        catalog.write_text("new\n")
        journal = {
            "schema": "claude-obsidian.transaction-journal.v1",
            "operation_id": "canvas-legacy-crashed",
            "operation_type": "canvas",
            "state": "applying",
            "writes": [
                {
                    "path": "wiki/canvases/index.md",
                    "mode": "replace",
                    "new_sha256": sha256_file(catalog),
                    "original_sha256": sha256_file(backups / "0000.original"),
                    "original_mode": 0o644,
                    "new_mode": 0o644,
                    "backup": "0000.original",
                }
            ],
            "applied": [],
        }
        (tx / "journal.json").write_text(json.dumps(journal))
        with MutationLock(vault) as mutation_lock:
            assert recover_incomplete(vault, mutation_lock=mutation_lock) == [
                "canvas-legacy-crashed"
            ]
        assert catalog.read_text() == "old\n"


def test_casefold_aliases_and_bundle_collisions_fail_portably() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        aliases = (
            ".GIT/config",
            ".VAULT-META/MUTATION.LOCK/owner.json",
            ".RAW/payload",
            "Wiki/Page.md",
        )
        for index, relative in enumerate(aliases):
            operation = {
                **bundle(
                    f"case-alias-{index}",
                    [{"path": relative, "mode": "create", "content": "blocked\n"}],
                ),
                "operation_type": "setup" if relative == ".RAW/payload" else "generic",
            }
            try:
                inspect_bundle(vault, operation)
            except TransactionValidationError as exc:
                assert exc.code in {"CASEFOLD_PATH_ALIAS", "RESERVED_WRITE_PATH"}, (
                    relative,
                    exc.code,
                )
            else:
                raise AssertionError(f"casefold policy alias must fail: {relative}")

        collision = bundle(
            "case-collision",
            [
                {"path": "wiki/Page.md", "mode": "create", "content": "one\n"},
                {"path": "wiki/page.md", "mode": "create", "content": "two\n"},
            ],
        )
        try:
            inspect_bundle(vault, collision)
        except TransactionValidationError as exc:
            assert exc.code == "CASEFOLD_PATH_COLLISION"
        else:
            raise AssertionError("case-colliding writes must fail on every platform")

        original_limit = transaction_module.MAX_PORTABLE_SIBLING_ENTRIES
        try:
            transaction_module.MAX_PORTABLE_SIBLING_ENTRIES = 1
            try:
                inspect_bundle(
                    vault,
                    bundle(
                        "bounded-sibling-enumeration",
                        [
                            {
                                "path": "wiki/new.md",
                                "mode": "create",
                                "content": "new\n",
                            }
                        ],
                    ),
                )
            except TransactionValidationError as exc:
                assert exc.code == "VAULT_DIRECTORY_LIMIT", (exc.code, str(exc))
            else:
                raise AssertionError("portable sibling enumeration must be bounded")
        finally:
            transaction_module.MAX_PORTABLE_SIBLING_ENTRIES = original_limit


def test_transaction_size_limits_match_recovery_and_reject_nonregular_content() -> None:
    names = (
        "MAX_TRANSACTION_FILE_BYTES",
        "MAX_TRANSACTION_TOTAL_BYTES",
        "MAX_RECOVERY_BACKUP_BYTES",
        "MAX_RECOVERY_TOTAL_BACKUP_BYTES",
    )
    original_limits = {name: getattr(transaction_module, name) for name in names}
    try:
        transaction_module.MAX_TRANSACTION_FILE_BYTES = 64
        transaction_module.MAX_TRANSACTION_TOTAL_BYTES = 128
        transaction_module.MAX_RECOVERY_BACKUP_BYTES = 64
        transaction_module.MAX_RECOVERY_TOTAL_BACKUP_BYTES = 128
        with tempfile.TemporaryDirectory() as td:
            vault = make_vault(Path(td) / "vault")
            oversized = vault / "wiki/Oversized.md"
            oversized.write_bytes(b"x" * 65)
            operation = bundle(
                "oversized-original",
                [
                    {
                        "path": "wiki/Oversized.md",
                        "mode": "replace",
                        "content": "small\n",
                    }
                ],
                {"wiki/Oversized.md": sha256_file(oversized)},
            )
            try:
                inspect_bundle(vault, operation)
            except TransactionValidationError as exc:
                assert exc.code == "TRANSACTION_FILE_TOO_LARGE"
            else:
                raise AssertionError(
                    "an unrecoverable oversized predecessor must be rejected"
                )
            assert oversized.read_bytes() == b"x" * 65
            assert not (vault / ".vault-meta").exists()

            inline = bundle(
                "oversized-inline",
                [{"path": "wiki/Inline.md", "mode": "create", "content": "y" * 65}],
            )
            try:
                inspect_bundle(vault, inline)
            except TransactionValidationError as exc:
                assert exc.code == "TRANSACTION_FILE_TOO_LARGE"
            else:
                raise AssertionError("oversized inline content must be rejected")

            content_directory = Path(td) / "content-directory"
            content_directory.mkdir()
            nonregular = bundle(
                "nonregular-content",
                [
                    {
                        "path": "wiki/Directory.md",
                        "mode": "create",
                        "content_file": str(content_directory),
                        "sha256": "0" * 64,
                    }
                ],
            )
            try:
                inspect_bundle(vault, nonregular)
            except TransactionValidationError as exc:
                assert exc.code == "CONTENT_FILE_NOT_REGULAR"
            else:
                raise AssertionError(
                    "non-regular content_file must fail before reading"
                )

        transaction_module.MAX_TRANSACTION_FILE_BYTES = 80
        transaction_module.MAX_TRANSACTION_TOTAL_BYTES = 100
        transaction_module.MAX_RECOVERY_BACKUP_BYTES = 80
        transaction_module.MAX_RECOVERY_TOTAL_BACKUP_BYTES = 100
        with tempfile.TemporaryDirectory() as td:
            vault = make_vault(Path(td) / "vault")
            aggregate = bundle(
                "oversized-total",
                [
                    {"path": "wiki/A.md", "mode": "create", "content": "a" * 60},
                    {"path": "wiki/B.md", "mode": "create", "content": "b" * 60},
                ],
            )
            try:
                inspect_bundle(vault, aggregate)
            except TransactionValidationError as exc:
                assert exc.code == "TRANSACTION_TOTAL_TOO_LARGE"
            else:
                raise AssertionError("aggregate transaction limit must be enforced")
            assert not (vault / "wiki/A.md").exists()
            assert not (vault / "wiki/B.md").exists()

        transaction_module.MAX_TRANSACTION_FILE_BYTES = 64
        transaction_module.MAX_TRANSACTION_TOTAL_BYTES = 128
        transaction_module.MAX_RECOVERY_BACKUP_BYTES = 64
        transaction_module.MAX_RECOVERY_TOTAL_BACKUP_BYTES = 128
        with tempfile.TemporaryDirectory() as td:
            vault = make_vault(Path(td) / "vault")
            target = vault / "wiki/Recoverable.md"
            target.write_bytes(b"o" * 64)
            operation = bundle(
                "limit-boundary-rollback",
                [
                    {
                        "path": "wiki/Recoverable.md",
                        "mode": "replace",
                        "content": "n" * 64,
                    }
                ],
                {"wiki/Recoverable.md": sha256_file(target)},
            )
            try:
                apply_bundle(vault, operation, fail_after=1)
            except RuntimeError as exc:
                assert "injected failure" in str(exc)
            else:
                raise AssertionError("boundary-sized failure injection must fire")
            assert target.read_bytes() == b"o" * 64
    finally:
        for name, value in original_limits.items():
            setattr(transaction_module, name, value)


def test_parent_swap_cannot_redirect_a_later_write() -> None:
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        vault = make_vault(base / "vault")
        nested = vault / "wiki/nested"
        nested.mkdir()
        outside = base / "outside"
        outside.mkdir()
        operation = bundle(
            "parent-swap",
            [
                {"path": "wiki/A.md", "mode": "create", "content": "# A\n"},
                {"path": "wiki/nested/B.md", "mode": "create", "content": "# B\n"},
            ],
        )

        def swap_parent(_: str, index: int) -> None:
            if index == 1:
                nested.rename(vault / "wiki/nested-original")
                nested.symlink_to(outside, target_is_directory=True)

        try:
            apply_bundle(vault, operation, progress=swap_parent)
        except Exception:
            pass
        else:
            raise AssertionError("a parent swap must abort the operation")
        assert not (outside / "B.md").exists()
        assert not (vault / "wiki/A.md").exists()


def test_rollback_parent_swap_never_unlinks_outside_file() -> None:
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        vault = make_vault(base / "vault")
        nested = vault / "wiki/nested"
        nested.mkdir()
        outside = base / "outside"
        outside.mkdir()
        payload = "# transaction file\n"
        operation = bundle(
            "rollback-parent-swap",
            [
                {
                    "path": "wiki/nested/A.md",
                    "mode": "create",
                    "content": payload,
                }
            ],
        )

        def swap_parent(_: str, __: int) -> None:
            nested.rename(vault / "wiki/nested-original")
            (outside / "A.md").write_text(payload, encoding="utf-8")
            nested.symlink_to(outside, target_is_directory=True)
            raise RuntimeError("injected after parent swap")

        try:
            apply_bundle(vault, operation, progress=swap_parent)
        except TransactionRecoveryError as exc:
            assert exc.code == "ROLLBACK_FAILED"
        else:
            raise AssertionError("unsafe parent swap must fail closed during rollback")
        assert (outside / "A.md").read_text(encoding="utf-8") == payload
        journal = json.loads(
            (
                vault / ".vault-meta/transactions/rollback-parent-swap/journal.json"
            ).read_text(encoding="utf-8")
        )
        assert journal["state"] == "rollback-failed"


def test_raw_payload_replace_rejected() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        source = vault / ".raw/source.md"
        source.write_text("source\n")
        try:
            apply_bundle(
                vault,
                bundle(
                    "raw-replace",
                    [
                        {
                            "path": ".raw/source.md",
                            "mode": "replace",
                            "content": "changed\n",
                        }
                    ],
                    operation_type="ingest",
                ),
            )
        except TransactionValidationError as exc:
            assert exc.code == "RAW_IS_CREATE_ONLY"
        else:
            raise AssertionError("raw replacement must fail")


def test_address_allocation_is_one_transaction() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        (vault / ".vault-meta").mkdir()
        (vault / ".vault-meta/address-counter.txt").write_text("1\n")
        (vault / ".raw/.manifest.json").write_text(
            json.dumps({"version": 1, "sources": {}, "address_map": {}})
        )
        result = apply_bundle(
            vault,
            {
                **bundle(
                    "addresses",
                    [
                        {
                            "path": "wiki/A.md",
                            "mode": "create",
                            "content": "---\ntype: concept\n---\n# A\n",
                        },
                        {
                            "path": "wiki/B.md",
                            "mode": "create",
                            "content": "---\ntype: concept\n---\n# B\n",
                        },
                    ],
                    operation_type="ingest",
                ),
                "address_requests": [
                    {"path": "wiki/A.md", "prefix": "c"},
                    {"path": "wiki/B.md", "prefix": "c"},
                ],
                "source_manifest_updates": {
                    ".raw/source.md": {"hash": "a" * 64, "pages_created": ["wiki/A.md"]}
                },
            },
        )
        assert result["changed_paths"] == [
            "wiki/A.md",
            "wiki/B.md",
            ".vault-meta/address-counter.txt",
            ".raw/.manifest.json",
        ]
        assert "address: c-000001" in (vault / "wiki/A.md").read_text()
        assert "address: c-000002" in (vault / "wiki/B.md").read_text()
        assert (vault / ".vault-meta/address-counter.txt").read_text() == "3\n"
        manifest = json.loads((vault / ".raw/.manifest.json").read_text())
        assert manifest["address_map"]["wiki/A.md"] == "c-000001"
        assert manifest["sources"][".raw/source.md"]["hash"] == "a" * 64


def test_address_detection_is_limited_to_frontmatter() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        (vault / ".vault-meta").mkdir()
        (vault / ".vault-meta/address-counter.txt").write_text("1\n", encoding="utf-8")
        (vault / ".raw/.manifest.json").write_text(
            json.dumps({"version": 1, "sources": {}, "address_map": {}}),
            encoding="utf-8",
        )
        apply_bundle(
            vault,
            {
                **bundle(
                    "body-address",
                    [
                        {
                            "path": "wiki/Body.md",
                            "mode": "create",
                            "content": (
                                "---\ntype: concept\n---\n\n"
                                "```yaml\naddress: c-999999\n```\n"
                            ),
                        }
                    ],
                    operation_type="ingest",
                ),
                "address_requests": [{"path": "wiki/Body.md", "prefix": "c"}],
            },
        )
        page = (vault / "wiki/Body.md").read_text(encoding="utf-8")
        assert page.startswith("---\naddress: c-000001\ntype: concept\n---\n")
        assert "```yaml\naddress: c-999999\n```" in page
        manifest = json.loads(
            (vault / ".raw/.manifest.json").read_text(encoding="utf-8")
        )
        assert manifest["address_map"]["wiki/Body.md"] == "c-000001"


def test_duplicate_or_unterminated_frontmatter_address_is_rejected() -> None:
    for operation_id, content, expected_code in (
        (
            "duplicate-address",
            "---\naddress: c-000001\naddress: c-000001\n---\n# Page\n",
            "DUPLICATE_ADDRESS",
        ),
        (
            "unterminated-address",
            "---\ntype: concept\n# Page\n",
            "ADDRESS_FRONTMATTER_UNTERMINATED",
        ),
    ):
        with tempfile.TemporaryDirectory() as td:
            vault = make_vault(Path(td) / "vault")
            (vault / ".vault-meta").mkdir()
            (vault / ".vault-meta/address-counter.txt").write_text(
                "1\n", encoding="utf-8"
            )
            (vault / ".raw/.manifest.json").write_text(
                json.dumps({"version": 1, "sources": {}, "address_map": {}}),
                encoding="utf-8",
            )
            operation = {
                **bundle(
                    operation_id,
                    [{"path": "wiki/Page.md", "mode": "create", "content": content}],
                    operation_type="ingest",
                ),
                "address_requests": [{"path": "wiki/Page.md", "prefix": "c"}],
            }
            try:
                apply_bundle(vault, operation)
            except TransactionValidationError as exc:
                assert exc.code == expected_code
            else:
                raise AssertionError(f"{expected_code} input must be rejected")
            assert not (vault / "wiki/Page.md").exists()
            assert (vault / ".vault-meta/address-counter.txt").read_text() == "1\n"


def test_corrupt_address_map_and_exhausted_counter_are_rejected() -> None:
    cases = (
        (
            {"wiki/Page.md": "c-000777\nstatus: compromised"},
            "1\n",
            "c",
            "INVALID_ADDRESS_MAP",
        ),
        ({"wiki/Page.md": "c-777"}, "1\n", "c", "INVALID_ADDRESS_MAP"),
        (
            {"wiki/Page.md": "c-000001", "wiki/Other.md": "c-000001"},
            "1\n",
            "c",
            "INVALID_ADDRESS_MAP",
        ),
        ({"wiki/Page.md": "l-000001"}, "1\n", "c", "ADDRESS_PREFIX_MISMATCH"),
        ({"../Page.md": "c-000001"}, "1\n", "c", "INVALID_ADDRESS_MAP"),
        ({"wiki/Other.md": "c-000001"}, "1\n", "c", "ADDRESS_COUNTER_COLLISION"),
        ({}, "1000000\n", "c", "ADDRESS_SPACE_EXHAUSTED"),
    )
    for index, (address_map, counter, prefix, expected_code) in enumerate(cases):
        with tempfile.TemporaryDirectory() as td:
            vault = make_vault(Path(td) / "vault")
            (vault / ".vault-meta").mkdir()
            (vault / ".vault-meta/address-counter.txt").write_text(
                counter, encoding="utf-8"
            )
            (vault / ".raw/.manifest.json").write_text(
                json.dumps({"version": 1, "sources": {}, "address_map": address_map}),
                encoding="utf-8",
            )
            operation = {
                **bundle(
                    f"corrupt-address-map-{index}",
                    [
                        {
                            "path": "wiki/Page.md",
                            "mode": "create",
                            "content": "---\ntype: concept\n---\n# Page\n",
                        }
                    ],
                    operation_type="ingest",
                ),
                "address_requests": [{"path": "wiki/Page.md", "prefix": prefix}],
            }
            try:
                inspect_bundle(vault, operation)
            except TransactionValidationError as exc:
                assert exc.code == expected_code, (exc.code, expected_code)
            else:
                raise AssertionError(f"{expected_code} input must be rejected")
            assert not (vault / "wiki/Page.md").exists()


def test_approved_expanded_plan_binds_managed_metadata() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        (vault / ".vault-meta").mkdir()
        counter = vault / ".vault-meta/address-counter.txt"
        counter.write_text("1\n", encoding="utf-8")
        (vault / ".raw/.manifest.json").write_text(
            json.dumps({"version": 1, "sources": {}, "address_map": {}}),
            encoding="utf-8",
        )
        operation = {
            **bundle(
                "approved-address",
                [
                    {
                        "path": "wiki/Approved.md",
                        "mode": "create",
                        "content": "---\ntitle: Approved\ntype: concept\n---\n# Approved\n",
                    }
                ],
                operation_type="ingest",
            ),
            "address_requests": [{"path": "wiki/Approved.md", "prefix": "c"}],
        }
        plan = inspect_bundle(vault, operation)
        counter.write_text("2\n", encoding="utf-8")
        try:
            apply_bundle(
                vault,
                operation,
                approved_plan_sha256=plan["approval_sha256"],
            )
        except TransactionValidationError as exc:
            assert exc.code == "PLAN_CHANGED"
        else:
            raise AssertionError("managed metadata drift must invalidate approval")
        assert not (vault / "wiki/Approved.md").exists()
        assert counter.read_text(encoding="utf-8") == "2\n"


def test_approval_is_bound_to_one_canonical_vault() -> None:
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        reviewed_vault = make_vault(base / "reviewed")
        other_vault = make_vault(base / "other")
        operation = bundle(
            "vault-bound-plan",
            [{"path": "wiki/A.md", "mode": "create", "content": "# A\n"}],
        )
        approval = inspect_bundle(reviewed_vault, operation)["approval_sha256"]
        try:
            apply_bundle(
                other_vault,
                operation,
                approved_plan_sha256=approval,
            )
        except TransactionValidationError as exc:
            assert exc.code == "PLAN_CHANGED"
        else:
            raise AssertionError("an approval from another vault must fail")
        assert not (other_vault / "wiki/A.md").exists()
        assert not (other_vault / ".vault-meta").exists()


def test_approval_is_bound_to_the_reviewed_vault_directory_object() -> None:
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        vault = make_vault(base / "vault")
        parked = base / "reviewed-vault"
        operation = bundle(
            "vault-object-bound-plan",
            [{"path": "wiki/A.md", "mode": "create", "content": "# A\n"}],
        )
        approval = inspect_bundle(vault, operation)["approval_sha256"]
        vault.rename(parked)
        replacement = make_vault(vault)
        try:
            apply_bundle(
                replacement,
                operation,
                approved_plan_sha256=approval,
            )
        except TransactionValidationError as exc:
            assert exc.code == "PLAN_CHANGED", (exc.code, str(exc))
        else:
            raise AssertionError(
                "a pathname-replacement vault must invalidate approval"
            )
        assert not (parked / "wiki/A.md").exists()
        assert not (replacement / "wiki/A.md").exists()
        assert not (replacement / ".vault-meta").exists()


def test_existing_vault_identity_cannot_use_the_init_transition_escape_hatch() -> None:
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        vault = make_vault(base / "vault")
        parked = base / "reviewed-vault"
        operation = bundle(
            "vault-transition-bypass",
            [{"path": "wiki/A.md", "mode": "create", "content": "# A\n"}],
        )
        plan = inspect_bundle(vault, operation)
        vault.rename(parked)
        replacement = make_vault(vault)
        try:
            apply_bundle(
                replacement,
                operation,
                approved_plan_sha256=plan["approval_sha256"],
                reviewed_vault_identity=plan["vault_identity"],
            )
        except TransactionValidationError as exc:
            assert exc.code == "INVALID_VAULT_TRANSITION", (exc.code, str(exc))
        else:
            raise AssertionError(
                "existing-vault identities cannot request Init transition"
            )
        assert not (replacement / "wiki/A.md").exists()
        assert not (replacement / ".vault-meta").exists()


def test_absent_init_transition_is_bound_to_the_reviewed_parent_object() -> None:
    with tempfile.TemporaryDirectory() as td:
        outer = Path(td)
        parent = outer / "parent"
        parent.mkdir()
        vault = parent / "vault"
        operation = bundle(
            "absent-parent-transition",
            [
                {
                    "path": "wiki/index.md",
                    "mode": "create",
                    "content": "# Index\n",
                }
            ],
            operation_type="setup",
        )
        reviewed = inspect_bundle(vault, operation)
        parked = outer / "reviewed-parent"
        parent.rename(parked)
        parent.mkdir()
        replacement = make_vault(vault)
        current_identity = inspect_bundle(replacement, operation)["vault_identity"]
        try:
            apply_bundle(
                replacement,
                operation,
                approved_plan_sha256=reviewed["approval_sha256"],
                reviewed_vault_identity=reviewed["vault_identity"],
                expected_current_vault_identity=current_identity,
            )
        except TransactionValidationError as exc:
            assert exc.code == "PLAN_CHANGED", (exc.code, str(exc))
        else:
            raise AssertionError("Init transition escaped the reviewed parent object")
        assert not (replacement / "wiki/index.md").exists()
        assert not (replacement / ".vault-meta").exists()


def test_absent_vault_root_rejects_portable_sibling_aliases() -> None:
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        for index, (sibling, requested) in enumerate((("Vault", "vault"), ("Ś", "ſ́"))):
            parent = base / f"parent-{index}"
            parent.mkdir()
            (parent / sibling).mkdir()
            operation = bundle(
                f"root-alias-{index}",
                [
                    {
                        "path": "wiki/index.md",
                        "mode": "create",
                        "content": "# Index\n",
                    }
                ],
                operation_type="setup",
            )
            try:
                inspect_bundle(parent / requested, operation)
            except TransactionValidationError as exc:
                assert exc.code == "CASEFOLD_PATH_ALIAS", (exc.code, str(exc))
            else:
                raise AssertionError(
                    "absent vault root accepted a portable sibling alias"
                )

        parent = base / "invalid-leaves"
        parent.mkdir()
        for requested in ("Cafe\u0301", "bad\nname", "bad\udcff"):
            operation = bundle(
                "invalid-root-leaf",
                [
                    {
                        "path": "wiki/index.md",
                        "mode": "create",
                        "content": "# Index\n",
                    }
                ],
                operation_type="setup",
            )
            try:
                inspect_bundle(parent / requested, operation)
            except TransactionValidationError as exc:
                assert exc.code == "INVALID_VAULT_ROOT_NAME", (exc.code, str(exc))
            else:
                raise AssertionError("vault root accepted a nonportable leaf name")


def test_sequential_transactions_reject_existing_unicode_portable_alias() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        first = bundle(
            "portable-alias-first",
            [{"path": "wiki/Ś.md", "mode": "create", "content": "# One\n"}],
        )
        second = bundle(
            "portable-alias-second",
            [{"path": "wiki/ſ́.md", "mode": "create", "content": "# Two\n"}],
        )
        apply_bundle(vault, first)
        try:
            apply_bundle(vault, second)
        except TransactionValidationError as exc:
            assert exc.code == "CASEFOLD_PATH_ALIAS", (exc.code, str(exc))
        else:
            raise AssertionError(
                "an existing NFC(casefold) alias must block publication"
            )
        assert (vault / "wiki/Ś.md").read_text(encoding="utf-8") == "# One\n"
        assert len(list((vault / "wiki").iterdir())) == 1


def test_approval_binds_existing_and_result_file_modes() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        target = vault / "wiki/A.md"
        target.write_text("before\n", encoding="utf-8")
        target.chmod(0o644)
        operation = bundle(
            "mode-bound-plan",
            [{"path": "wiki/A.md", "mode": "replace", "content": "after\n"}],
        )
        operation["expected_hashes"]["wiki/A.md"] = sha256_file(target)
        approval = inspect_bundle(vault, operation)["approval_sha256"]
        target.chmod(0o755)
        try:
            apply_bundle(vault, operation, approved_plan_sha256=approval)
        except TransactionValidationError as exc:
            assert exc.code == "PLAN_CHANGED"
        else:
            raise AssertionError("chmod after inspect must invalidate approval")
        assert target.read_text(encoding="utf-8") == "before\n"
        assert target.stat().st_mode & 0o777 == 0o755
        assert not (vault / ".vault-meta").exists()


def test_idempotent_replay_rejects_byte_and_mode_drift() -> None:
    for drift in ("bytes", "mode"):
        with tempfile.TemporaryDirectory() as td:
            vault = make_vault(Path(td) / "vault")
            operation = bundle(
                f"completed-{drift}",
                [{"path": "wiki/A.md", "mode": "create", "content": "created\n"}],
            )
            approval = inspect_bundle(vault, operation)["approval_sha256"]
            apply_bundle(vault, operation, approved_plan_sha256=approval)
            target = vault / "wiki/A.md"
            if drift == "bytes":
                target.write_text("later user edit\n", encoding="utf-8")
            else:
                target.chmod(0o755)
            try:
                apply_bundle(vault, operation, approved_plan_sha256=approval)
            except TransactionConflict as exc:
                assert exc.code == "OPERATION_RESULT_DRIFT"
            else:
                raise AssertionError(
                    f"completed-operation {drift} drift must not report success"
                )
            if drift == "bytes":
                assert target.read_text(encoding="utf-8") == "later user edit\n"
            else:
                assert target.stat().st_mode & 0o777 == 0o755


def test_completed_history_drift_does_not_block_unrelated_new_operation() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        first = bundle(
            "history-one",
            [{"path": "wiki/A.md", "mode": "create", "content": "first\n"}],
        )
        apply_bundle(vault, first)
        (vault / "wiki/A.md").write_text("manual Obsidian edit\n", encoding="utf-8")
        second = bundle(
            "history-two",
            [{"path": "wiki/B.md", "mode": "create", "content": "second\n"}],
        )
        apply_bundle(vault, second)
        assert (vault / "wiki/A.md").read_text() == "manual Obsidian edit\n"
        assert (vault / "wiki/B.md").read_text() == "second\n"


def test_operation_id_cannot_hide_different_bundle() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        first = bundle(
            "same-id", [{"path": "wiki/A.md", "mode": "create", "content": "# A\n"}]
        )
        apply_bundle(vault, first)
        before = {
            path.relative_to(vault): (path.read_bytes(), path.stat().st_mode)
            for path in vault.rglob("*")
            if path.is_file()
        }
        second = bundle(
            "same-id", [{"path": "wiki/B.md", "mode": "create", "content": "# B\n"}]
        )
        try:
            apply_bundle(vault, second)
        except TransactionConflict as exc:
            assert exc.code == "OPERATION_ID_REUSED"
        else:
            raise AssertionError("operation ID reuse must fail")
        assert before == {
            path.relative_to(vault): (path.read_bytes(), path.stat().st_mode)
            for path in vault.rglob("*")
            if path.is_file()
        }
        assert not (vault / "wiki/B.md").exists()


def test_corrupt_prior_result_hash_metadata_precedes_reuse_comparison() -> None:
    for field in ("bundle_sha256", "expanded_bundle_sha256", "approval_sha256", "operation_type"):
        for mutation in ("missing", "nonstring", "bad-hash"):
            with tempfile.TemporaryDirectory() as td:
                vault = make_vault(Path(td) / "vault")
                operation = bundle(
                    "corrupt-prior-metadata",
                    [{"path": "wiki/A.md", "mode": "create", "content": "# A\n"}],
                )
                approval = inspect_bundle(vault, operation)["approval_sha256"]
                apply_bundle(vault, operation, approved_plan_sha256=approval)
                result_path = (
                    vault
                    / ".vault-meta/transactions/corrupt-prior-metadata/changed-paths.json"
                )
                result = json.loads(result_path.read_text(encoding="utf-8"))
                if mutation == "missing":
                    result.pop(field)
                elif mutation == "nonstring":
                    result[field] = []
                else:
                    result[field] = "g" * 64
                result_path.write_text(json.dumps(result), encoding="utf-8")
                before = {
                    path.relative_to(vault): (path.read_bytes(), path.stat().st_mode)
                    for path in vault.rglob("*")
                    if path.is_file()
                }
                try:
                    apply_bundle(vault, operation, approved_plan_sha256=approval)
                except TransactionRecoveryError as exc:
                    assert exc.code == "CORRUPT_RESULT", (
                        field,
                        mutation,
                        exc.code,
                        str(exc),
                    )
                else:
                    raise AssertionError(
                        f"corrupt prior {field} metadata was accepted: {mutation}"
                    )
                assert before == {
                    path.relative_to(vault): (path.read_bytes(), path.stat().st_mode)
                    for path in vault.rglob("*")
                    if path.is_file()
                }


def test_inspect_is_read_only() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        operation = bundle(
            "inspect", [{"path": "wiki/A.md", "mode": "create", "content": "# A\n"}]
        )
        before = sorted(path.relative_to(vault).as_posix() for path in vault.rglob("*"))
        plan = inspect_bundle(vault, operation)
        after = sorted(path.relative_to(vault).as_posix() for path in vault.rglob("*"))
        assert plan["changed_paths"] == ["wiki/A.md"]
        assert before == after


def test_binary_content_file_is_hash_checked_and_create_only() -> None:
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        vault = make_vault(base / "vault")
        source = base / "source.bin"
        payload = b"\x00\xffbinary\n"
        source.write_bytes(payload)
        digest = hashlib.sha256(payload).hexdigest()
        operation = bundle(
            "binary-source",
            [
                {
                    "path": ".raw/captured/example.bin",
                    "mode": "create",
                    "content_file": str(source),
                    "sha256": digest,
                }
            ],
            operation_type="capture",
        )
        assert (
            inspect_bundle(vault, operation)["hashes"][".raw/captured/example.bin"]
            == digest
        )
        apply_bundle(vault, operation)
        assert (vault / ".raw/captured/example.bin").read_bytes() == payload

        unbound = bundle(
            "binary-unbound",
            [
                {
                    "path": ".raw/captured/unbound.bin",
                    "mode": "create",
                    "content_file": str(source),
                }
            ],
            operation_type="capture",
        )
        try:
            inspect_bundle(vault, unbound)
        except TransactionValidationError as exc:
            assert exc.code == "CONTENT_HASH_REQUIRED"
        else:
            raise AssertionError(
                "content_file bytes must be bound to the reviewed bundle"
            )

        changed = bundle(
            "binary-mismatch",
            [
                {
                    "path": ".raw/captured/changed.bin",
                    "mode": "create",
                    "content_file": str(source),
                    "sha256": digest,
                }
            ],
            operation_type="capture",
        )
        source.write_bytes(b"changed")
        try:
            apply_bundle(vault, changed)
        except TransactionValidationError as exc:
            assert exc.code == "CONTENT_HASH_MISMATCH"
        else:
            raise AssertionError("changed binary content must fail its declared hash")
        assert not (vault / ".raw/captured/changed.bin").exists()


def _hold_lock(
    vault: str, ready: multiprocessing.Event, release: multiprocessing.Event
) -> None:
    with MutationLock(Path(vault), timeout=1):
        ready.set()
        release.wait(5)


def _address_worker(vault: str, number: int, queue: multiprocessing.Queue) -> None:
    path = f"wiki/Page-{number}.md"
    operation = {
        **bundle(
            f"address-{number}",
            [
                {
                    "path": path,
                    "mode": "create",
                    "content": (
                        "---\ntype: concept\nstatus: developing\ncreated: 2026-01-01\n"
                        "updated: 2026-01-01\ntags: [test]\n---\n"
                        f"# Page {number}\n"
                    ),
                }
            ],
            operation_type="ingest",
        ),
        "address_requests": [{"path": path, "prefix": "c"}],
    }
    try:
        # Ten writers queue for one lock; this checks consistency, not speed.
        apply_bundle(Path(vault), operation, timeout=60)
    except Exception as exc:
        queue.put((number, False, repr(exc)))
    else:
        queue.put((number, True, ""))


def test_fresh_lock_survives_and_times_out() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        ready = multiprocessing.Event()
        release = multiprocessing.Event()
        process = multiprocessing.Process(
            target=_hold_lock, args=(str(vault), ready, release)
        )
        process.start()
        assert ready.wait(3)
        try:
            MutationLock(vault, timeout=0.1, stale_after=0).acquire()
        except TransactionConflict as exc:
            assert exc.code == "LOCK_TIMEOUT"
        else:
            raise AssertionError("live lock must survive cleanup")
        release.set()
        process.join(3)
        assert process.exitcode == 0


def test_explicit_recovery_can_reap_stale_pid_reuse_lock() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        lock = vault / ".vault-meta/mutation.lock"
        lock.mkdir(parents=True)
        (lock / "owner.json").write_text(
            json.dumps(
                {
                    "schema": "claude-obsidian.mutation-lock.v1",
                    "pid": os.getpid(),
                    "token": "stale-owner",
                    "host": socket.gethostname(),
                    "started_epoch": 0,
                }
            ),
            encoding="utf-8",
        )
        try:
            MutationLock(vault, timeout=0, stale_after=0).acquire()
        except TransactionConflict as exc:
            assert exc.code == "LOCK_TIMEOUT"
        else:
            raise AssertionError(
                "automatic recovery must not steal a possibly live lock"
            )
        assert lock.is_dir()

        with MutationLock(
            vault,
            timeout=0,
            stale_after=0,
            force_stale_lock=True,
        ):
            assert lock.is_dir()
        assert not lock.exists()


def test_force_stale_lock_reaps_dead_same_host_owner_before_stale_after() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        lock = vault / ".vault-meta/mutation.lock"
        lock.mkdir(parents=True)
        (lock / "owner.json").write_text(
            json.dumps(
                {
                    "schema": "claude-obsidian.mutation-lock.v1",
                    "pid": 999999,
                    "token": "dead-owner",
                    "host": socket.gethostname(),
                    "started_epoch": time.time() - 780,
                }
            ),
            encoding="utf-8",
        )
        original_alive = transaction_module._process_alive
        transaction_module._process_alive = lambda pid: False
        try:
            try:
                MutationLock(vault, timeout=0, stale_after=3600.0).acquire()
            except TransactionConflict as exc:
                assert exc.code == "LOCK_TIMEOUT"
            else:
                raise AssertionError("automatic recovery must not steal a young lock")
            assert lock.is_dir()

            with MutationLock(
                vault,
                timeout=0,
                stale_after=3600.0,
                force_stale_lock=True,
            ):
                assert lock.is_dir()
            assert not lock.exists()
        finally:
            transaction_module._process_alive = original_alive


def test_force_stale_lock_does_not_reap_a_live_same_host_owner() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        lock = vault / ".vault-meta/mutation.lock"
        lock.mkdir(parents=True)
        (lock / "owner.json").write_text(
            json.dumps(
                {
                    "schema": "claude-obsidian.mutation-lock.v1",
                    "pid": os.getpid(),
                    "token": "live-owner",
                    "host": socket.gethostname(),
                    "started_epoch": time.time() - 780,
                }
            ),
            encoding="utf-8",
        )
        try:
            MutationLock(
                vault,
                timeout=0,
                stale_after=3600.0,
                force_stale_lock=True,
            ).acquire()
        except TransactionConflict as exc:
            assert exc.code == "LOCK_TIMEOUT"
        else:
            raise AssertionError("force must never reap a live same-host owner")
        assert lock.is_dir()
        assert (lock / "owner.json").is_file()


def test_force_stale_lock_keeps_the_age_gate_for_a_foreign_host_owner() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        lock = vault / ".vault-meta/mutation.lock"
        lock.mkdir(parents=True)
        (lock / "owner.json").write_text(
            json.dumps(
                {
                    "schema": "claude-obsidian.mutation-lock.v1",
                    "pid": 999999,
                    "token": "foreign-owner",
                    "host": f"not-{socket.gethostname()}",
                    "started_epoch": time.time() - 780,
                }
            ),
            encoding="utf-8",
        )
        try:
            MutationLock(
                vault,
                timeout=0,
                stale_after=3600.0,
                force_stale_lock=True,
            ).acquire()
        except TransactionConflict as exc:
            assert exc.code == "LOCK_TIMEOUT"
        else:
            raise AssertionError("force must keep the age gate off this host")
        assert lock.is_dir()
        assert (lock / "owner.json").is_file()


def test_ownerless_mutation_lock_requires_explicit_force() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        lock_path = vault / ".vault-meta/mutation.lock"
        lock_path.mkdir(parents=True)
        os.utime(lock_path, (0, 0))
        try:
            MutationLock(vault, timeout=0, stale_after=0).acquire()
        except TransactionConflict as exc:
            assert exc.code == "LOCK_TIMEOUT"
        else:
            raise AssertionError("ownerless lock must not be stolen without force")
        assert lock_path.is_dir()

        with MutationLock(
            vault,
            timeout=0,
            stale_after=0,
            force_stale_lock=True,
        ):
            assert (lock_path / "owner.json").is_file()
        assert not lock_path.exists()


def test_mutation_lock_release_and_reaping_ignore_replaced_external_alias() -> None:
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        vault = make_vault(base / "vault")
        lock = MutationLock(vault, timeout=0)
        lock.acquire()

        displaced = lock.path.with_name("mutation.lock.displaced")
        os.rename(lock.path, displaced)
        outside = base / "outside-mutation-lock"
        outside.mkdir()
        outside_owner = outside / "owner.json"
        outside_owner.write_text(
            json.dumps(
                {
                    "schema": "claude-obsidian.mutation-lock.v1",
                    "pid": os.getpid(),
                    "token": lock.token,
                    "host": socket.gethostname(),
                    "started_epoch": 0,
                    "external_marker": "must-survive",
                }
            ),
            encoding="utf-8",
        )
        before = outside_owner.read_bytes()
        lock.path.symlink_to(outside, target_is_directory=True)

        try:
            lock.release()
        except TransactionError as exc:
            assert exc.code == "LOCK_OWNERSHIP_LOST"
        else:
            raise AssertionError("a replaced mutation lock path must fail closed")
        assert lock.path.is_symlink()
        assert outside_owner.read_bytes() == before
        assert (displaced / "owner.json").is_file()

        try:
            MutationLock(
                vault,
                timeout=0,
                stale_after=0,
                force_stale_lock=True,
            ).acquire()
        except TransactionConflict as exc:
            assert exc.code == "LOCK_TIMEOUT"
        else:
            raise AssertionError(
                "forced reaping must not follow an external lock alias"
            )
        assert lock.path.is_symlink()
        assert outside_owner.read_bytes() == before


def test_mutation_lock_serializes_across_meta_directory_replacement() -> None:
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        vault = make_vault(base / "vault")
        first = MutationLock(vault, timeout=0)
        first.acquire()

        held_meta = vault / ".vault-meta-held"
        os.rename(vault / ".vault-meta", held_meta)
        replacement_meta = vault / ".vault-meta"
        replacement_lock = replacement_meta / "mutation.lock"
        replacement_lock.mkdir(parents=True)
        replacement_owner = replacement_lock / "owner.json"
        replacement_owner.write_text(
            json.dumps(
                {
                    "schema": "claude-obsidian.mutation-lock.v1",
                    "pid": 999999,
                    "token": first.token,
                    "host": socket.gethostname(),
                    "started_epoch": 0,
                    "replacement_marker": "must-survive",
                }
            ),
            encoding="utf-8",
        )
        before = replacement_owner.read_bytes()

        try:
            MutationLock(
                vault,
                timeout=0,
                stale_after=0,
                force_stale_lock=True,
            ).acquire()
        except TransactionConflict as exc:
            assert exc.code == "LOCK_TIMEOUT"
        else:
            raise AssertionError("vault advisory lock must span metadata replacement")
        assert replacement_owner.read_bytes() == before
        assert (held_meta / "mutation.lock/owner.json").is_file()

        first.release()
        assert not (held_meta / "mutation.lock").exists()
        assert replacement_owner.read_bytes() == before


def test_apply_runtime_namespaces_are_descriptor_anchored() -> None:
    for variant in ("root", "meta", "transactions", "operation", "backups"):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            vault = make_vault(base / "vault")
            victim = vault / "wiki/A.md"
            victim.write_text("old\n", encoding="utf-8")
            operation_id = f"namespace-{variant}"
            operation = bundle(
                operation_id,
                [{"path": "wiki/A.md", "mode": "replace", "content": "new\n"}],
                {"wiki/A.md": sha256_file(victim)},
            )
            external = base / f"external-{variant}"
            external.mkdir()
            sentinel = external / "sentinel.bin"
            sentinel.write_bytes(b"external-must-not-change\x00")
            parked: Path | None = None

            def swap_namespace(_relative: str, _index: int) -> None:
                nonlocal parked
                if variant == "root":
                    selected = vault
                    parked = base / "vault-held"
                elif variant == "meta":
                    selected = vault / ".vault-meta"
                    parked = vault / ".vault-meta-held"
                elif variant == "transactions":
                    selected = vault / ".vault-meta/transactions"
                    parked = selected.with_name("transactions-held")
                elif variant == "operation":
                    selected = vault / f".vault-meta/transactions/{operation_id}"
                    parked = selected.with_name(f"{operation_id}-held")
                else:
                    selected = (
                        vault / f".vault-meta/transactions/{operation_id}/backups"
                    )
                    parked = selected.with_name("backups-held")
                selected.rename(parked)
                selected.symlink_to(external, target_is_directory=True)

            try:
                apply_bundle(vault, operation, progress=swap_namespace)
            except TransactionError as exc:
                assert exc.code in {
                    "VAULT_NAMESPACE_CHANGED",
                    "RUNTIME_NAMESPACE_CHANGED",
                }, (variant, exc.code, str(exc))
            else:
                raise AssertionError(f"{variant} runtime replacement must fail closed")

            assert sentinel.read_bytes() == b"external-must-not-change\x00"
            assert sorted(path.name for path in external.iterdir()) == ["sentinel.bin"]
            assert parked is not None
            restored = parked / "wiki/A.md" if variant == "root" else victim
            assert restored.read_text(encoding="utf-8") == "old\n"


def test_meta_managed_targets_rollback_inside_pinned_namespace() -> None:
    cases = (
        (
            "configuration",
            ".vault-meta/mode.json",
            '{"schema":"claude-obsidian.vault-mode.v1","mode":"generic"}\n',
            '{"schema":"claude-obsidian.vault-mode.v1","mode":"para"}\n',
        ),
        ("setup", ".vault-meta/address-counter.txt", "1\n", "2\n"),
    )
    for operation_type, relative, old_content, new_content in cases:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            vault = make_vault(base / "vault")
            target = vault / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(old_content, encoding="utf-8")
            operation = bundle(
                f"meta-target-{operation_type}",
                [{"path": relative, "mode": "replace", "content": new_content}],
                {relative: sha256_file(target)},
                operation_type=operation_type,
            )
            external_meta = base / f"external-meta-{operation_type}"
            external_meta.mkdir()
            external_target = external_meta / Path(relative).name
            external_target.write_bytes(b"external-meta-sentinel\n")
            external_before = external_target.read_bytes()
            held_meta = vault / f".vault-meta-held-{operation_type}"

            def swap_meta(_relative: str, _index: int) -> None:
                (vault / ".vault-meta").rename(held_meta)
                (vault / ".vault-meta").symlink_to(
                    external_meta, target_is_directory=True
                )

            try:
                apply_bundle(vault, operation, progress=swap_meta)
            except TransactionError as exc:
                assert exc.code == "RUNTIME_NAMESPACE_CHANGED"
            else:
                raise AssertionError(
                    "metadata replacement must roll back the pinned target"
                )
            assert (held_meta / Path(relative).name).read_text(
                encoding="utf-8"
            ) == old_content
            assert external_target.read_bytes() == external_before
            assert sorted(path.name for path in external_meta.iterdir()) == [
                Path(relative).name
            ]


def test_recovery_never_reads_a_replaced_external_operation() -> None:
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        vault = make_vault(base / "vault")
        victim = vault / "wiki/victim.md"
        victim.write_text("victim-safe\n", encoding="utf-8")
        operation_id = "recovery-operation-swap"
        transaction = vault / f".vault-meta/transactions/{operation_id}"
        (transaction / "backups").mkdir(parents=True)
        benign = {
            "schema": "claude-obsidian.transaction-journal.v1",
            "operation_id": operation_id,
            "operation_type": "generic",
            "state": "applying",
            "writes": [
                {
                    "path": "wiki/victim.md",
                    "mode": "create",
                    "new_sha256": sha256_file(victim),
                    "original_sha256": None,
                    "original_mode": None,
                    "new_mode": 0o644,
                    "backup": "0000.original",
                }
            ],
            "applied": [],
        }
        (transaction / "journal.json").write_text(json.dumps(benign), encoding="utf-8")
        external = base / "external-recovery-operation"
        external.mkdir()
        external_journal = external / "journal.json"
        external_journal.write_bytes(b"external-journal-must-survive\n")
        external_before = external_journal.read_bytes()
        parked = transaction.with_name(f"{operation_id}-held")
        original_read = transaction_module._read_runtime_json_at
        swapped = False

        def swapping_read(
            directory_fd,
            name,
            *,
            label,
            limit=transaction_module.MAX_TRANSACTION_RUNTIME_JSON_BYTES,
        ):
            nonlocal swapped
            if name == "journal.json" and not swapped:
                swapped = True
                transaction.rename(parked)
                transaction.symlink_to(external, target_is_directory=True)
            return original_read(directory_fd, name, label=label, limit=limit)

        transaction_module._read_runtime_json_at = swapping_read
        try:
            with MutationLock(vault) as mutation_lock:
                try:
                    recover_incomplete(vault, mutation_lock=mutation_lock)
                except TransactionError as exc:
                    assert exc.code == "RUNTIME_NAMESPACE_CHANGED"
                else:
                    raise AssertionError(
                        "recovery operation replacement must fail closed"
                    )
        finally:
            transaction_module._read_runtime_json_at = original_read
        assert victim.read_text(encoding="utf-8") == "victim-safe\n"
        assert external_journal.read_bytes() == external_before
        assert sorted(path.name for path in external.iterdir()) == ["journal.json"]


def _seed_runtime_read_probe(base: Path) -> tuple[Path, bytes]:
    """Write one bounded runtime file used by the stability read probes."""

    target = base / "runtime-file.json"
    payload = b'{"schema": "claude-obsidian.runtime-read-probe.v1"}\n'
    target.write_bytes(payload)
    return target, payload


def test_read_runtime_bytes_tolerates_a_single_external_mtime_touch() -> None:
    if not transaction_module._supports_confined_dirfd():
        return
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        target, payload = _seed_runtime_read_probe(base)
        directory_fd = os.open(base, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        original_fstat = os.fstat
        calls = 0

        def counting_fstat(descriptor):
            nonlocal calls
            calls += 1
            if calls == 2:
                stamp = original_fstat(descriptor).st_mtime_ns + 5_000_000_000
                os.utime(target, ns=(stamp, stamp))
            return original_fstat(descriptor)

        os.fstat = counting_fstat
        try:
            read = transaction_module._read_runtime_bytes_at(
                directory_fd,
                "runtime-file.json",
                label="runtime read probe",
                limit=1024,
            )
        finally:
            os.fstat = original_fstat
            os.close(directory_fd)
        assert read == payload
        assert calls >= 3


def test_read_runtime_bytes_fails_closed_on_a_genuine_size_change() -> None:
    if not transaction_module._supports_confined_dirfd():
        return
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        target, payload = _seed_runtime_read_probe(base)
        directory_fd = os.open(base, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        original_fstat = os.fstat
        calls = 0

        def counting_fstat(descriptor):
            nonlocal calls
            calls += 1
            if calls == 2:
                target.write_bytes(payload + b"external-append-must-fail-closed\n")
            return original_fstat(descriptor)

        os.fstat = counting_fstat
        try:
            transaction_module._read_runtime_bytes_at(
                directory_fd,
                "runtime-file.json",
                label="runtime read probe",
                limit=1024,
            )
        except TransactionRecoveryError as exc:
            assert exc.code == "CORRUPT_RUNTIME_STATE"
        else:
            raise AssertionError("a genuine runtime size change must fail closed")
        finally:
            os.fstat = original_fstat
            os.close(directory_fd)


def test_read_runtime_bytes_fails_closed_on_a_same_size_content_change() -> None:
    if not transaction_module._supports_confined_dirfd():
        return
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        target, payload = _seed_runtime_read_probe(base)
        directory_fd = os.open(base, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        original_fstat = os.fstat
        calls = 0
        tampered = bytes(reversed(payload))
        assert len(tampered) == len(payload) and tampered != payload

        def counting_fstat(descriptor):
            nonlocal calls
            calls += 1
            if calls == 2:
                target.write_bytes(tampered)
            return original_fstat(descriptor)

        os.fstat = counting_fstat
        try:
            transaction_module._read_runtime_bytes_at(
                directory_fd,
                "runtime-file.json",
                label="runtime read probe",
                limit=1024,
            )
        except TransactionRecoveryError as exc:
            assert exc.code == "CORRUPT_RUNTIME_STATE"
        else:
            raise AssertionError("a same-size content change must fail closed")
        finally:
            os.fstat = original_fstat
            os.close(directory_fd)


def test_read_runtime_bytes_ignores_an_unmoved_clock_on_a_same_size_change() -> None:
    """A coarse file clock must not hide a rewrite between the two reads."""

    if not transaction_module._supports_confined_dirfd():
        return
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        target, payload = _seed_runtime_read_probe(base)
        stamp = target.stat().st_mtime_ns
        directory_fd = os.open(base, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        original_fstat = os.fstat
        calls = 0

        def rewriting_fstat(descriptor):
            nonlocal calls
            calls += 1
            if calls == 2:
                target.write_bytes(bytes(reversed(payload)))
                os.utime(target, ns=(stamp, stamp))
            observed = original_fstat(descriptor)
            assert observed.st_mtime_ns == stamp
            return observed

        os.fstat = rewriting_fstat
        try:
            transaction_module._read_runtime_bytes_at(
                directory_fd,
                "runtime-file.json",
                label="runtime read probe",
                limit=1024,
            )
        except TransactionRecoveryError as exc:
            assert exc.code == "CORRUPT_RUNTIME_STATE"
        else:
            raise AssertionError("an unmoved mtime must not hide a content change")
        finally:
            os.fstat = original_fstat
            os.close(directory_fd)


def test_unknown_operation_type_lists_the_valid_types() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        bundle = {
            "schema": BUNDLE_SCHEMA,
            "operation_id": "wrong-type",
            "operation_type": "lint-repair",
            "expected_hashes": {},
            "writes": [],
        }
        for call in (transaction_module.inspect_bundle, apply_bundle):
            try:
                call(vault, bundle)
            except TransactionValidationError as exc:
                assert exc.code == "INVALID_OPERATION_TYPE"
                assert "'lint-repair'" in str(exc)
                for name in transaction_module.OPERATION_TYPES:
                    assert name in str(exc), name
            else:
                raise AssertionError("an unknown operation type must be refused")


def test_runtime_directory_cardinality_and_removal_are_bounded() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        transactions = vault / ".vault-meta/transactions"
        for name in ("one", "two", "three"):
            (transactions / name).mkdir(parents=True)
        original_entries = transaction_module.MAX_TRANSACTION_RUNTIME_ENTRIES
        try:
            transaction_module.MAX_TRANSACTION_RUNTIME_ENTRIES = 2
            try:
                recover_incomplete(vault)
            except TransactionRecoveryError as exc:
                assert exc.code == "CORRUPT_RUNTIME_STATE"
                assert "entry safety limit" in str(exc)
            else:
                raise AssertionError("transactions enumeration must be bounded")
            assert sorted(path.name for path in transactions.iterdir()) == [
                "one",
                "three",
                "two",
            ]
        finally:
            transaction_module.MAX_TRANSACTION_RUNTIME_ENTRIES = original_entries

    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        orphan = vault / ".vault-meta/transactions/orphan-budget"
        orphan.mkdir(parents=True)
        (orphan / "one.tmp").write_text("one", encoding="utf-8")
        (orphan / "two.tmp").write_text("two", encoding="utf-8")
        original_tree = transaction_module.MAX_TRANSACTION_RUNTIME_TREE_ENTRIES
        try:
            transaction_module.MAX_TRANSACTION_RUNTIME_TREE_ENTRIES = 1
            try:
                recover_incomplete(vault)
            except TransactionRecoveryError as exc:
                assert exc.code == "CORRUPT_RUNTIME_STATE"
                assert "entry safety limit" in str(exc)
            else:
                raise AssertionError("runtime removal traversal must be bounded")
            assert sorted(path.name for path in orphan.iterdir()) == [
                "one.tmp",
                "two.tmp",
            ]
        finally:
            transaction_module.MAX_TRANSACTION_RUNTIME_TREE_ENTRIES = original_tree


def test_runtime_removal_enumerates_through_a_fresh_descriptor() -> None:
    if not transaction_module._supports_confined_dirfd():
        return
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        transactions = vault / ".vault-meta/transactions"
        operation = transactions / "cursor-at-end"
        backups = operation / "backups"
        backups.mkdir(parents=True)
        (operation / "bundle.json").write_text("{}\n", encoding="utf-8")
        (backups / "original.bin").write_bytes(b"original\n")

        parent_fd = os.open(
            transactions,
            os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0),
        )
        operation_fd = transaction_module._open_runtime_directory_at(
            parent_fd, "cursor-at-end", create=False
        )
        try:
            try:
                os.lseek(operation_fd, 0, os.SEEK_END)
            except OSError:
                return
            transaction_module._remove_pinned_runtime_tree_at(
                parent_fd, "cursor-at-end", operation_fd
            )
        finally:
            os.close(operation_fd)
            os.close(parent_fd)
        assert not operation.exists()


def test_mutation_and_runtime_descriptors_do_not_leak() -> None:
    descriptor_directory = next(
        (path for path in (Path("/proc/self/fd"), Path("/dev/fd")) if path.is_dir()),
        None,
    )
    if descriptor_directory is None:
        return
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        baseline = len(os.listdir(descriptor_directory))
        for _ in range(100):
            with MutationLock(vault) as mutation_lock:
                root_fd = mutation_lock.duplicate_root_fd()
                parent_fd = mutation_lock.duplicate_parent_fd()
                transactions_fd = mutation_lock.open_metadata_dir_fd(
                    "transactions", create=True
                )
                os.close(transactions_fd)
                os.close(parent_fd)
                os.close(root_fd)
        for index in range(20):
            assert (
                apply_bundle(
                    vault,
                    bundle(
                        f"fd-stress-{index}",
                        [
                            {
                                "path": f"wiki/FD-{index}.md",
                                "mode": "create",
                                "content": f"# FD {index}\n",
                            }
                        ],
                    ),
                )["status"]
                == "complete"
            )
        assert len(os.listdir(descriptor_directory)) == baseline


def test_recover_interrupted_journal() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        original = vault / "wiki/A.md"
        original.write_text("old\n")
        tx = vault / ".vault-meta/transactions/crashed"
        backups = tx / "backups"
        backups.mkdir(parents=True)
        (backups / "0000.original").write_text("old\n")
        original.write_text("new\n")
        journal = {
            "schema": "claude-obsidian.transaction-journal.v1",
            "operation_id": "crashed",
            "operation_type": "generic",
            "state": "applying",
            "writes": [
                {
                    "path": "wiki/A.md",
                    "mode": "replace",
                    "new_sha256": sha256_file(original),
                    "original_sha256": sha256_file(backups / "0000.original"),
                    "original_mode": 0o644,
                    "new_mode": 0o644,
                    "backup": "0000.original",
                }
            ],
            "applied": [],
        }
        (tx / "journal.json").write_text(json.dumps(journal))
        with MutationLock(vault) as mutation_lock:
            assert recover_incomplete(vault, mutation_lock=mutation_lock) == ["crashed"]
        assert original.read_text() == "old\n"


def test_recovery_conflicts_when_a_replace_target_was_deleted_externally() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        missing = vault / "wiki/Missing.md"
        replacement = vault / "wiki/Replacement.md"
        already_old = vault / "wiki/Already-Old.md"
        created = vault / "wiki/Created.md"
        absent_create = vault / "wiki/Absent-Create.md"
        old_missing = b"old missing\n"
        old_replacement = b"old replacement\n"
        new_replacement = b"new replacement\n"
        old_already = b"already restored\n"
        new_already = b"transaction version\n"
        created_content = b"created by transaction\n"
        replacement.write_bytes(new_replacement)
        already_old.write_bytes(old_already)
        created.write_bytes(created_content)

        transaction = vault / ".vault-meta/transactions/missing-replace"
        backups = transaction / "backups"
        backups.mkdir(parents=True)
        originals = (old_missing, old_replacement, old_already)
        for index, content in enumerate(originals):
            (backups / f"{index:04d}.original").write_bytes(content)
        writes = [
            {
                "path": "wiki/Missing.md",
                "mode": "replace",
                "new_sha256": hashlib.sha256(b"new missing\n").hexdigest(),
                "original_sha256": hashlib.sha256(old_missing).hexdigest(),
                "original_mode": 0o644,
                "new_mode": 0o644,
                "backup": "0000.original",
            },
            {
                "path": "wiki/Replacement.md",
                "mode": "replace",
                "new_sha256": hashlib.sha256(new_replacement).hexdigest(),
                "original_sha256": hashlib.sha256(old_replacement).hexdigest(),
                "original_mode": 0o644,
                "new_mode": 0o644,
                "backup": "0001.original",
            },
            {
                "path": "wiki/Already-Old.md",
                "mode": "replace",
                "new_sha256": hashlib.sha256(new_already).hexdigest(),
                "original_sha256": hashlib.sha256(old_already).hexdigest(),
                "original_mode": 0o644,
                "new_mode": 0o644,
                "backup": "0002.original",
            },
            {
                "path": "wiki/Created.md",
                "mode": "create",
                "new_sha256": hashlib.sha256(created_content).hexdigest(),
                "original_sha256": None,
                "original_mode": None,
                "new_mode": 0o644,
                "backup": "0003.original",
            },
            {
                "path": "wiki/Absent-Create.md",
                "mode": "create",
                "new_sha256": hashlib.sha256(b"absent create\n").hexdigest(),
                "original_sha256": None,
                "original_mode": None,
                "new_mode": 0o644,
                "backup": "0004.original",
            },
        ]
        journal = {
            "schema": "claude-obsidian.transaction-journal.v1",
            "operation_id": "missing-replace",
            "operation_type": "generic",
            "state": "applying",
            "writes": writes,
            "applied": [write["path"] for write in writes],
        }
        (transaction / "journal.json").write_text(json.dumps(journal), encoding="utf-8")

        try:
            with MutationLock(vault) as mutation_lock:
                recover_incomplete(vault, mutation_lock=mutation_lock)
        except TransactionRecoveryError as exc:
            assert exc.code == "ROLLBACK_FAILED", (exc.code, str(exc))
            assert "wiki/Missing.md" in str(exc)
        else:
            raise AssertionError("a missing replacement target must conflict during recovery")

        assert not missing.exists()
        assert replacement.read_bytes() == old_replacement
        assert already_old.read_bytes() == old_already
        assert not created.exists()
        assert not absent_create.exists()
        retained = json.loads((transaction / "journal.json").read_text(encoding="utf-8"))
        assert retained["state"] == "rollback-failed"
        assert any("wiki/Missing.md" in item for item in retained["recovery_failures"])


def test_recovery_rejects_unbound_or_indirect_backups_before_any_write() -> None:
    attacks = ("absolute", "traversal", "symlink", "wrong-index")
    for attack in attacks:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            vault = make_vault(base / "vault")
            first = vault / "wiki/A.md"
            second = vault / "wiki/B.md"
            first.write_text("new A\n", encoding="utf-8")
            second.write_text("new B\n", encoding="utf-8")
            tx = vault / f".vault-meta/transactions/recovery-{attack}"
            backups = tx / "backups"
            backups.mkdir(parents=True)
            old_a = b"old A\n"
            old_b = b"old B\n"
            outside = base / "outside-secret"
            outside.write_bytes(old_a)
            (backups / "0001.original").write_bytes(old_b)

            backup_value = "0000.original"
            if attack == "absolute":
                backup_value = str(outside)
            elif attack == "traversal":
                backup_value = "../outside-secret"
            elif attack == "symlink":
                (backups / "0000.original").symlink_to(outside)
            elif attack == "wrong-index":
                (backups / "0000.original").write_bytes(old_a)
                backup_value = "0001.original"

            journal = {
                "schema": "claude-obsidian.transaction-journal.v1",
                "operation_id": f"recovery-{attack}",
                "operation_type": "generic",
                "state": "applying",
                "writes": [
                    {
                        "path": "wiki/A.md",
                        "mode": "replace",
                        "new_sha256": sha256_file(first),
                        "original_sha256": hashlib.sha256(old_a).hexdigest(),
                        "original_mode": 0o644,
                        "new_mode": 0o644,
                        "backup": backup_value,
                    },
                    {
                        "path": "wiki/B.md",
                        "mode": "replace",
                        "new_sha256": sha256_file(second),
                        "original_sha256": hashlib.sha256(old_b).hexdigest(),
                        "original_mode": 0o644,
                        "new_mode": 0o644,
                        "backup": "0001.original",
                    },
                ],
                "applied": ["wiki/A.md", "wiki/B.md"],
            }
            (tx / "journal.json").write_text(json.dumps(journal), encoding="utf-8")
            try:
                with MutationLock(vault) as mutation_lock:
                    recover_incomplete(vault, mutation_lock=mutation_lock)
            except TransactionRecoveryError as exc:
                assert exc.code == "CORRUPT_JOURNAL", (attack, exc.code, str(exc))
            else:
                raise AssertionError(f"unsafe recovery backup must fail: {attack}")
            assert first.read_text(encoding="utf-8") == "new A\n"
            assert second.read_text(encoding="utf-8") == "new B\n"
            assert outside.read_bytes() == old_a


def test_recovery_covers_orphan_and_finalization_windows() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        transactions = vault / ".vault-meta/transactions"
        orphan = transactions / "orphan-window"
        orphan.mkdir(parents=True)
        operation = bundle(
            "orphan-window",
            [{"path": "wiki/orphan.md", "mode": "create", "content": "recovered\n"}],
        )
        result = apply_bundle(vault, operation)
        assert result["status"] == "complete"
        assert (vault / "wiki/orphan.md").read_text(encoding="utf-8") == "recovered\n"

        transaction = transactions / "orphan-window"
        journal_path = transaction / "journal.json"
        journal = json.loads(journal_path.read_text(encoding="utf-8"))
        journal["state"] = "applying"
        journal_path.write_text(json.dumps(journal), encoding="utf-8")
        with MutationLock(vault) as mutation_lock:
            assert recover_incomplete(vault, mutation_lock=mutation_lock) == [
                "orphan-window"
            ]
        finalized = json.loads(journal_path.read_text(encoding="utf-8"))
        assert finalized["state"] == "complete"

        result_path = transaction / "changed-paths.json"
        result_path.unlink()
        with MutationLock(vault) as mutation_lock:
            assert recover_incomplete(vault, mutation_lock=mutation_lock) == [
                "orphan-window"
            ]
        reconstructed = json.loads(result_path.read_text(encoding="utf-8"))
        assert reconstructed["status"] == "complete"
        assert reconstructed["hashes"]["wiki/orphan.md"] == sha256_file(
            vault / "wiki/orphan.md"
        )


def test_complete_result_reconstruction_uses_bounded_journal_validation() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        operation_id = "complete-over-limit"
        result = apply_bundle(
            vault,
            bundle(
                operation_id,
                [
                    {
                        "path": "wiki/one.md",
                        "mode": "create",
                        "content": "one\n",
                    },
                    {
                        "path": "wiki/two.md",
                        "mode": "create",
                        "content": "two\n",
                    },
                ],
            ),
        )
        transaction = vault / ".vault-meta/transactions" / operation_id
        (transaction / "changed-paths.json").unlink()
        original_limit = transaction_module.MAX_TRANSACTION_WRITES
        try:
            transaction_module.MAX_TRANSACTION_WRITES = 1
            try:
                recover_incomplete(vault)
            except TransactionRecoveryError as exc:
                assert exc.code == "CORRUPT_JOURNAL", (exc.code, str(exc))
                assert "write-count limit" in str(exc)
            else:
                raise AssertionError(
                    "complete-result reconstruction must enforce the journal write cap"
                )
        finally:
            transaction_module.MAX_TRANSACTION_WRITES = original_limit
        assert not (transaction / "changed-paths.json").exists()
        assert (vault / "wiki/one.md").read_text(encoding="utf-8") == "one\n"
        assert (vault / "wiki/two.md").read_text(encoding="utf-8") == "two\n"
        assert result["changed_paths"] == ["wiki/one.md", "wiki/two.md"]


def test_complete_result_reconstruction_rejects_existing_portable_alias() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        operation_id = "complete-portable-alias"
        apply_bundle(
            vault,
            bundle(
                operation_id,
                [{"path": "wiki/Ś.md", "mode": "create", "content": "one\n"}],
            ),
        )
        transaction = vault / ".vault-meta/transactions" / operation_id
        result_path = transaction / "changed-paths.json"
        result_path.unlink()
        canonical_path = vault / "wiki/Ś.md"
        alias_path = vault / "wiki/ſ́.md"
        alias_path.write_text("outside alias\n", encoding="utf-8")
        if canonical_path.samefile(alias_path):
            assert len(list((vault / "wiki").iterdir())) == 1
            return
        try:
            recover_incomplete(vault)
        except TransactionRecoveryError as exc:
            assert exc.code == "CORRUPT_JOURNAL", (exc.code, str(exc))
        else:
            raise AssertionError("recovery must not certify a portable path alias")
        assert not result_path.exists()


def test_recovery_always_correlates_and_validates_existing_results() -> None:
    for drift in ("complete-hash", "incomplete-correlation"):
        with tempfile.TemporaryDirectory() as td:
            vault = make_vault(Path(td) / "vault")
            operation_id = f"result-{drift}"
            apply_bundle(
                vault,
                bundle(
                    operation_id,
                    [
                        {
                            "path": "wiki/result.md",
                            "mode": "create",
                            "content": "ok\n",
                        }
                    ],
                ),
            )
            transaction = vault / ".vault-meta/transactions" / operation_id
            result_path = transaction / "changed-paths.json"
            journal_path = transaction / "journal.json"
            result = json.loads(result_path.read_text(encoding="utf-8"))
            if drift == "complete-hash":
                result["hashes"]["wiki/result.md"] = "0" * 64
            else:
                journal = json.loads(journal_path.read_text(encoding="utf-8"))
                journal["state"] = "applying"
                journal_path.write_text(json.dumps(journal), encoding="utf-8")
                result["approval_sha256"] = "0" * 64
            result_path.write_text(json.dumps(result), encoding="utf-8")
            try:
                recover_incomplete(vault)
            except TransactionRecoveryError as exc:
                assert exc.code == "CORRUPT_RESULT", (exc.code, str(exc))
            else:
                raise AssertionError(f"recovery accepted result drift: {drift}")


def test_completed_replay_requires_bound_journal_and_bundle() -> None:
    import copy

    for change in ("missing-journal", "missing-bundle", "empty-coverage", "status", "journal-state-type",
                   "operation-id", "operation-type", "journal-coverage", "saved-bundle"):
        with tempfile.TemporaryDirectory() as td:
            vault = make_vault(Path(td) / "vault")
            operation = bundle("bound-replay", [
                {"path": "wiki/one.md", "mode": "create", "content": "one\n"},
                {"path": "wiki/two.md", "mode": "create", "content": "two\n"},
            ])
            approval = inspect_bundle(vault, operation)["approval_sha256"]
            result = apply_bundle(vault, operation, approved_plan_sha256=approval)
            directory = vault / ".vault-meta/transactions/bound-replay"
            result_path = directory / "changed-paths.json"
            journal_path = directory / "journal.json"
            saved_path = directory / "bundle.json"
            changed = copy.deepcopy(result)
            if change == "missing-journal":
                journal_path.unlink()
            elif change == "missing-bundle":
                saved_path.unlink()
            elif change == "empty-coverage":
                changed.update(changed_paths=[], hashes={}, modes={})
            elif change == "status":
                changed["status"] = "failed"
            elif change == "operation-id":
                changed["operation_id"] = "another-operation"
            elif change == "operation-type":
                changed["operation_type"] = "save"
            elif change == "journal-state-type":
                journal = json.loads(journal_path.read_text())
                journal["state"] = ["complete"]
                journal_path.write_text(json.dumps(journal))
            elif change == "journal-coverage":
                journal = json.loads(journal_path.read_text())
                journal["writes"] = journal["writes"][:1]
                journal_path.write_text(json.dumps(journal))
                changed["changed_paths"] = changed["changed_paths"][:1]
                changed["hashes"].pop("wiki/two.md")
                changed["modes"].pop("wiki/two.md")
            else:
                saved = json.loads(saved_path.read_text())
                saved["writes"][0]["content"] = "different\n"
                saved_path.write_text(json.dumps(saved))
            result_path.write_text(json.dumps(changed))
            before = {p.relative_to(vault).as_posix(): p.read_bytes()
                      for p in vault.rglob("*") if p.is_file()}
            try:
                apply_bundle(vault, operation, approved_plan_sha256=approval)
            except TransactionError:
                pass
            else:
                raise AssertionError(f"replay accepted unbound completion evidence: {change}")
            after = {p.relative_to(vault).as_posix(): p.read_bytes()
                     for p in vault.rglob("*") if p.is_file()}
            assert before == after, change


def test_unrelated_operation_preserves_receipt_only_history() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        directory = vault / ".vault-meta/transactions/legacy-receipt"
        directory.mkdir(parents=True)
        receipt = b'{"legacy":true}\n'
        (directory / "changed-paths.json").write_bytes(receipt)
        operation = bundle("new-after-legacy", [
            {"path": "wiki/new.md", "mode": "create", "content": "new\n"},
        ])
        result = apply_bundle(vault, operation)
        assert result["status"] == "complete"
        assert (directory / "changed-paths.json").read_bytes() == receipt


def test_ten_concurrent_address_transactions_remain_consistent() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        (vault / ".vault-meta").mkdir()
        (vault / ".vault-meta/address-counter.txt").write_text("1\n")
        (vault / ".raw/.manifest.json").write_text(
            json.dumps({"version": 1, "sources": {}, "address_map": {}})
        )
        queue: multiprocessing.Queue = multiprocessing.Queue()
        workers = [
            multiprocessing.Process(
                target=_address_worker, args=(str(vault), number, queue)
            )
            for number in range(10)
        ]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(75)
            assert worker.exitcode == 0
        outcomes = [queue.get(timeout=2) for _ in workers]
        assert all(ok for _, ok, _ in outcomes), outcomes
        manifest = json.loads((vault / ".raw/.manifest.json").read_text())
        addresses = list(manifest["address_map"].values())
        assert len(addresses) == 10
        assert len(set(addresses)) == 10
        assert (vault / ".vault-meta/address-counter.txt").read_text() == "11\n"
        for number in range(10):
            page = (vault / f"wiki/Page-{number}.md").read_text()
            address = manifest["address_map"][f"wiki/Page-{number}.md"]
            assert f"address: {address}" in page


def test_external_change_to_an_unapplied_target_rolls_back_and_unblocks() -> None:
    for change in ("delete", "edit"):
        with tempfile.TemporaryDirectory() as td:
            vault = make_vault(Path(td) / "vault")
            for leaf in ("A", "B", "C"):
                (vault / f"wiki/{leaf}.md").write_text(f"old {leaf}\n", encoding="utf-8")
            operation = bundle(
                f"unapplied-{change}",
                [{"path": f"wiki/{leaf}.md", "mode": "replace", "content": f"new {leaf}\n"} for leaf in ("A", "B", "C")],
                {f"wiki/{leaf}.md": sha256_file(vault / f"wiki/{leaf}.md") for leaf in ("A", "B", "C")},
            )
            approval = inspect_bundle(vault, operation)["approval_sha256"]
            target = vault / "wiki/B.md"

            def external_editor(path: str, index: int) -> None:
                if index == 1:
                    if change == "delete":
                        target.unlink()
                    else:
                        target.write_text("user edit\n", encoding="utf-8")
                    # A later untouched target also changes; it was never written.
                    (vault / "wiki/C.md").write_text("later user edit\n", encoding="utf-8")

            try:
                apply_bundle(vault, operation, approved_plan_sha256=approval, progress=external_editor)
            except TransactionConflict as exc:
                assert exc.code == "EXPECTED_HASH_MISMATCH", (change, exc.code, str(exc))
            else:
                raise AssertionError("an external change before apply must conflict")
            assert (vault / "wiki/A.md").read_text(encoding="utf-8") == "old A\n"
            if change == "delete":
                assert not target.exists(), "an externally deleted target must not be resurrected"
            else:
                assert target.read_text(encoding="utf-8") == "user edit\n"
            assert (vault / "wiki/C.md").read_text(encoding="utf-8") == "later user edit\n"
            journal = json.loads(
                (vault / f".vault-meta/transactions/unapplied-{change}/journal.json").read_text()
            )
            assert journal["state"] == "rolled-back", journal
            assert journal["applied"] == ["wiki/A.md"]
            assert "recovery_failures" not in journal
            unrelated = bundle("unrelated-after-conflict", [{"path": "wiki/D.md", "mode": "create", "content": "D\n"}])
            assert apply_bundle(vault, unrelated)["status"] == "complete"
            assert (vault / "wiki/D.md").read_text(encoding="utf-8") == "D\n"


def test_never_started_write_stays_out_of_failed_or_interrupted_rollback() -> None:
    # A rollback that fails, or a process that dies before rolling back, must
    # not later widen recovery to a target whose write never began.
    for scenario in ("rollback-failed", "identical-create", "crash-before-rollback"):
        with tempfile.TemporaryDirectory() as td:
            vault = make_vault(Path(td) / "vault")
            (vault / "wiki/A.md").write_text("old A\n", encoding="utf-8")
            if scenario == "identical-create":
                writes = [
                    {"path": "wiki/A.md", "mode": "replace", "content": "new A\n"},
                    {"path": "wiki/B.md", "mode": "create", "content": "shared B\n"},
                ]
                expected = {"wiki/A.md": sha256_file(vault / "wiki/A.md"), "wiki/B.md": None}
            else:
                (vault / "wiki/B.md").write_text("old B\n", encoding="utf-8")
                writes = [
                    {"path": f"wiki/{leaf}.md", "mode": "replace", "content": f"new {leaf}\n"}
                    for leaf in ("A", "B")
                ]
                expected = {f"wiki/{leaf}.md": sha256_file(vault / f"wiki/{leaf}.md") for leaf in ("A", "B")}
            operation = bundle(f"bounded-{scenario}", writes, expected)
            external_b = "shared B\n" if scenario == "identical-create" else "user B\n"
            if scenario == "crash-before-rollback":
                bundle_path = Path(td) / "bundle.json"
                bundle_path.write_text(json.dumps(operation), encoding="utf-8")
                child = (
                    "import json, os, sys\n"
                    "from pathlib import Path\n"
                    "sys.path.insert(0, sys.argv[1])\n"
                    "import claude_obsidian.transaction as t\n"
                    "vault = Path(sys.argv[2])\n"
                    "t._restore_journal = lambda *a, **k: os._exit(9)\n"
                    "def edit(path, index):\n"
                    "    if index == 1:\n"
                    "        (vault / 'wiki/B.md').write_text('user B\\n', encoding='utf-8')\n"
                    "t.apply_bundle(vault, json.loads(Path(sys.argv[3]).read_text()), progress=edit)\n"
                )
                completed = subprocess.run(
                    [sys.executable, "-B", "-c", child, str(ROOT), str(vault), str(bundle_path)],
                    check=False,
                )
                assert completed.returncode == 9, completed.returncode
                with MutationLock(vault, timeout=2, force_stale_lock=True) as lock:
                    assert recover_incomplete(vault, mutation_lock=lock) == [operation["operation_id"]]
            else:
                def external_editor(path: str, index: int) -> None:
                    if index == 1:
                        (vault / "wiki/A.md").write_text("user A\n", encoding="utf-8")
                        (vault / "wiki/B.md").write_text(external_b, encoding="utf-8")

                try:
                    apply_bundle(vault, operation, progress=external_editor)
                except TransactionRecoveryError as exc:
                    assert exc.code == "ROLLBACK_FAILED", exc.code
                    assert "wiki/B.md" not in str(exc), str(exc)
                else:
                    raise AssertionError("an edited applied target must fail rollback")
                # The user resolves the reported target and keeps their own B.
                (vault / "wiki/A.md").write_text("old A\n", encoding="utf-8")
                assert recover_incomplete(vault) == [operation["operation_id"]]
            assert (vault / "wiki/A.md").read_text(encoding="utf-8") == "old A\n"
            assert (vault / "wiki/B.md").read_text(encoding="utf-8") == external_b, scenario
            journal = json.loads(
                (vault / f".vault-meta/transactions/{operation['operation_id']}/journal.json").read_text()
            )
            assert journal["state"] == "rolled-back", journal
            assert journal["in_flight"] is None, journal
            unrelated = bundle(f"after-{scenario}", [{"path": "wiki/D.md", "mode": "create", "content": "D\n"}])
            assert apply_bundle(vault, unrelated)["status"] == "complete"

def test_recovery_skips_journal_writes_that_never_started() -> None:
    for state in ("applying", "prepared"):
        with tempfile.TemporaryDirectory() as td:
            vault = make_vault(Path(td) / "vault")
            transaction = vault / ".vault-meta/transactions/never-started"
            backups = transaction / "backups"
            backups.mkdir(parents=True)
            writes = []
            for index, leaf in enumerate(("A", "B", "C")):
                old = f"old {leaf}\n".encode()
                (backups / f"{index:04d}.original").write_bytes(old)
                writes.append({
                    "path": f"wiki/{leaf}.md",
                    "mode": "replace",
                    "new_sha256": hashlib.sha256(f"new {leaf}\n".encode()).hexdigest(),
                    "original_sha256": hashlib.sha256(old).hexdigest(),
                    "original_mode": 0o644,
                    "new_mode": 0o644,
                    "backup": f"{index:04d}.original",
                })
            # A applied, B in flight (written, not yet journaled), C never started
            # and later deleted by an external editor.
            (vault / "wiki/A.md").write_text("new A\n" if state == "applying" else "old A\n")
            (vault / "wiki/B.md").write_text("new B\n" if state == "applying" else "user B\n")
            journal = {
                "schema": "claude-obsidian.transaction-journal.v1",
                "operation_id": "never-started",
                "operation_type": "generic",
                "state": state,
                "writes": writes,
                "applied": ["wiki/A.md"] if state == "applying" else [],
            }
            (transaction / "journal.json").write_text(json.dumps(journal), encoding="utf-8")
            with MutationLock(vault) as mutation_lock:
                assert recover_incomplete(vault, mutation_lock=mutation_lock) == ["never-started"]
            assert (vault / "wiki/A.md").read_text() == "old A\n"
            assert (vault / "wiki/B.md").read_text() == ("old B\n" if state == "applying" else "user B\n")
            assert not (vault / "wiki/C.md").exists()
            retained = json.loads((transaction / "journal.json").read_text(encoding="utf-8"))
            assert retained["state"] == "rolled-back", retained


def _replayable_operation(vault: Path, operation_id: str) -> tuple[dict, str]:
    (vault / "wiki/A.md").write_text("old A\n", encoding="utf-8")
    operation = bundle(
        operation_id,
        [
            {"path": "wiki/A.md", "mode": "replace", "content": "new A\n"},
            {"path": "wiki/B.md", "mode": "create", "content": "B\n"},
        ],
        {"wiki/A.md": sha256_file(vault / "wiki/A.md")},
    )
    approval = inspect_bundle(vault, operation)["approval_sha256"]
    apply_bundle(vault, operation, approved_plan_sha256=approval)
    return operation, approval


def test_malformed_replay_and_recovery_state_are_controlled_errors() -> None:
    deep = "[" * 200_000 + "]" * 200_000

    def edit_json(name: str, change):
        def apply(directory: Path) -> None:
            document = json.loads((directory / name).read_text())
            change(document)
            (directory / name).write_text(json.dumps(document))
        return apply

    replay_cases = {
        "deep-result": lambda directory: (directory / "changed-paths.json").write_text(deep),
        "deep-journal": lambda directory: (directory / "journal.json").write_text(deep),
        "deep-bundle": lambda directory: (directory / "bundle.json").write_text(deep),
        "journal-mode-list": edit_json("journal.json", lambda d: d["writes"][0].__setitem__("mode", ["replace"])),
        "journal-state-prepared": edit_json("journal.json", lambda d: d.__setitem__("state", "prepared")),
    }
    for name, mutate in replay_cases.items():
        with tempfile.TemporaryDirectory() as td:
            vault = make_vault(Path(td) / "vault")
            operation, approval = _replayable_operation(vault, "malformed-replay")
            mutate(vault / ".vault-meta/transactions/malformed-replay")
            before = {p.relative_to(vault).as_posix(): p.read_bytes() for p in vault.rglob("*") if p.is_file()}
            try:
                apply_bundle(vault, operation, approved_plan_sha256=approval)
            except TransactionError as exc:
                assert exc.code in {"CORRUPT_RESULT", "CORRUPT_RUNTIME_STATE", "CORRUPT_JOURNAL"}, (name, exc.code)
            else:
                raise AssertionError(f"malformed replay state was accepted: {name}")
            after = {p.relative_to(vault).as_posix(): p.read_bytes() for p in vault.rglob("*") if p.is_file()}
            assert before == after, name
            assert not (vault / ".vault-meta/mutation.lock").exists(), name

    recovery_cases = {
        "operation-type-list": lambda d: d.__setitem__("operation_type", ["generic"]),
        "mode-list": lambda d: d["writes"][0].__setitem__("mode", ["replace"]),
    }
    for name, change in recovery_cases.items():
        with tempfile.TemporaryDirectory() as td:
            vault = make_vault(Path(td) / "vault")
            _replayable_operation(vault, "malformed-recovery")
            directory = vault / ".vault-meta/transactions/malformed-recovery"
            (directory / "changed-paths.json").unlink()
            journal = json.loads((directory / "journal.json").read_text())
            journal["state"] = "applying"
            change(journal)
            (directory / "journal.json").write_text(json.dumps(journal))
            try:
                recover_incomplete(vault)
            except TransactionRecoveryError as exc:
                assert exc.code == "CORRUPT_JOURNAL", (name, exc.code)
            else:
                raise AssertionError(f"malformed recovery journal was accepted: {name}")
            assert (vault / "wiki/A.md").read_text() == "new A\n"

    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        path = Path(td) / "deep.json"
        path.write_text(deep)
        listed = Path(td) / "listed.json"
        listed.write_text(json.dumps(bundle("listed-mode", [{"path": "wiki/x.md", "mode": ["create"], "content": "x\n"}])))
        for source, code in ((path, "INVALID_BUNDLE"), (listed, "INVALID_WRITE_MODE")):
            for action in (inspect_bundle, apply_bundle):
                try:
                    action(vault, source)
                except TransactionValidationError as exc:
                    assert exc.code == code, (source.name, exc.code)
                else:
                    raise AssertionError(f"malformed bundle was accepted: {source.name}")
        assert not (vault / "wiki/x.md").exists()
        assert not (vault / ".vault-meta/transactions/listed-mode").exists()
        assert not (vault / ".vault-meta/mutation.lock").exists()


def _run_bounded(program: str, *args: str) -> subprocess.CompletedProcess:
    """Run a probe in a child so a blocking FIFO open fails the test, not hangs it."""

    try:
        return subprocess.run(
            [sys.executable, "-B", "-c", program, *args],
            cwd=ROOT, capture_output=True, text=True, timeout=30,
        )
    except subprocess.TimeoutExpired as exc:
        raise AssertionError(f"probe blocked: {program[:200]}") from exc


def test_fifo_targets_and_retained_paths_fail_without_blocking() -> None:
    if not hasattr(os, "mkfifo"):
        return
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        os.mkfifo(vault / "wiki/Pipe.md")
        program = """import sys
from pathlib import Path
from claude_obsidian.transaction import TransactionError, _safe_file_state, read_vault_regular, inspect_bundle, BUNDLE_SCHEMA
vault = Path(sys.argv[1])
for probe in (lambda: read_vault_regular(vault, 'wiki/Pipe.md'), lambda: _safe_file_state(vault, 'wiki/Pipe.md'),
              lambda: inspect_bundle(vault, {'schema': BUNDLE_SCHEMA, 'operation_id': 'fifo-target', 'operation_type': 'generic',
                                             'expected_hashes': {'wiki/Pipe.md': '0' * 64},
                                             'writes': [{'path': 'wiki/Pipe.md', 'mode': 'replace', 'content': 'x\\n'}]})):
    try:
        probe()
    except TransactionError as exc:
        print(exc.code)
    else:
        print('ACCEPTED')
"""
        run = _run_bounded(program, str(vault))
        assert run.returncode == 0, run.stderr
        assert run.stdout.split() == ["UNSAFE_VAULT_PATH"] * 3, run.stdout

    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        operation, approval = _replayable_operation(vault, "fifo-replay")
        (vault / "wiki/B.md").unlink()
        os.mkfifo(vault / "wiki/B.md")
        source = Path(td) / "bundle.json"
        source.write_text(json.dumps(operation))
        run = _run_bounded(
            "import runpy, sys; sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], run_name='__main__')",
            str(ROOT / "scripts/claude-obsidian.py"), "transaction", "apply", str(source),
            "--vault", str(vault), "--approved-plan-sha256", approval,
        )
        assert run.returncode == 75, (run.returncode, run.stderr)
        assert "OPERATION_RESULT_DRIFT" in run.stderr and "Traceback" not in run.stderr, run.stderr
        assert not (vault / ".vault-meta/mutation.lock").exists()


def main() -> None:
    test_invalid_operation_types_fail_before_runtime_state()
    test_external_change_to_an_unapplied_target_rolls_back_and_unblocks()
    test_recovery_skips_journal_writes_that_never_started()
    test_never_started_write_stays_out_of_failed_or_interrupted_rollback()
    test_malformed_replay_and_recovery_state_are_controlled_errors()
    test_fifo_targets_and_retained_paths_fail_without_blocking()
    test_canvas_structures_and_reference_paths_are_validated_before_writes()
    test_base_checks_report_the_supported_validation_depth()
    test_legacy_canvas_content_stays_recoverable()
    multiprocessing.set_start_method("fork" if os.name != "nt" else "spawn", force=True)
    test_apply_and_idempotent_result()
    test_failure_rolls_back_every_write()
    test_rolled_back_operation_can_be_retried()
    test_expected_hash_conflict_changes_nothing()
    test_read_preconditions_are_bound_into_plan_approval()
    test_every_write_requires_a_canonical_precondition()
    test_paths_require_nfc_and_file_bundles_reject_duplicate_json_keys()
    test_mapping_bundle_is_a_deep_snapshot_before_hash_and_apply()
    test_bundle_files_are_bounded_regular_and_no_follow()
    test_write_cardinality_and_runtime_json_share_one_recovery_envelope()
    test_runtime_symlinks_and_reserved_lock_descendants_fail_closed()
    test_all_runtime_lock_cache_and_temp_paths_are_reserved()
    test_product_runtime_and_declared_operation_scopes_are_enforced()
    test_operation_types_enforce_least_privilege_path_contracts()
    test_canvas_catalog_avoids_wiki_index_basename()
    test_legacy_canvas_catalog_journals_stay_recoverable()
    test_casefold_aliases_and_bundle_collisions_fail_portably()
    test_transaction_size_limits_match_recovery_and_reject_nonregular_content()
    test_parent_swap_cannot_redirect_a_later_write()
    test_rollback_parent_swap_never_unlinks_outside_file()
    test_raw_payload_replace_rejected()
    test_address_allocation_is_one_transaction()
    test_address_detection_is_limited_to_frontmatter()
    test_duplicate_or_unterminated_frontmatter_address_is_rejected()
    test_corrupt_address_map_and_exhausted_counter_are_rejected()
    test_approved_expanded_plan_binds_managed_metadata()
    test_approval_is_bound_to_one_canonical_vault()
    test_approval_is_bound_to_the_reviewed_vault_directory_object()
    test_existing_vault_identity_cannot_use_the_init_transition_escape_hatch()
    test_absent_init_transition_is_bound_to_the_reviewed_parent_object()
    test_absent_vault_root_rejects_portable_sibling_aliases()
    test_sequential_transactions_reject_existing_unicode_portable_alias()
    test_approval_binds_existing_and_result_file_modes()
    test_idempotent_replay_rejects_byte_and_mode_drift()
    test_completed_history_drift_does_not_block_unrelated_new_operation()
    test_operation_id_cannot_hide_different_bundle()
    test_corrupt_prior_result_hash_metadata_precedes_reuse_comparison()
    test_inspect_is_read_only()
    test_binary_content_file_is_hash_checked_and_create_only()
    test_fresh_lock_survives_and_times_out()
    test_explicit_recovery_can_reap_stale_pid_reuse_lock()
    test_force_stale_lock_reaps_dead_same_host_owner_before_stale_after()
    test_force_stale_lock_does_not_reap_a_live_same_host_owner()
    test_force_stale_lock_keeps_the_age_gate_for_a_foreign_host_owner()
    test_ownerless_mutation_lock_requires_explicit_force()
    test_mutation_lock_release_and_reaping_ignore_replaced_external_alias()
    test_mutation_lock_serializes_across_meta_directory_replacement()
    test_apply_runtime_namespaces_are_descriptor_anchored()
    test_meta_managed_targets_rollback_inside_pinned_namespace()
    test_recovery_never_reads_a_replaced_external_operation()
    test_read_runtime_bytes_tolerates_a_single_external_mtime_touch()
    test_read_runtime_bytes_fails_closed_on_a_genuine_size_change()
    test_read_runtime_bytes_fails_closed_on_a_same_size_content_change()
    test_read_runtime_bytes_ignores_an_unmoved_clock_on_a_same_size_change()
    test_unknown_operation_type_lists_the_valid_types()
    test_runtime_directory_cardinality_and_removal_are_bounded()
    test_runtime_removal_enumerates_through_a_fresh_descriptor()
    test_remove_operation_closes_directory_descriptors_before_rmdir()
    test_completed_history_recovery_skips_backup_reads_and_alias_scans()
    test_prune_transactions_skips_active_and_pending_checkpoints_and_unbricks_cap()
    test_validate_markdown_accepts_crlf_empty_eof_and_yaml_ellipsis()
    test_lock_helpers_handle_boot_id_flock_held_permission_error_and_sigterm_guard()
    test_lock_start_ticks_and_nonlocal_fstatfs_rejection()
    test_audit_remediation_invariants_for_address_requests_content_file_prune_and_rollback()
    test_mutation_and_runtime_descriptors_do_not_leak()
    test_recover_interrupted_journal()
    test_recovery_conflicts_when_a_replace_target_was_deleted_externally()
    test_recovery_rejects_unbound_or_indirect_backups_before_any_write()
    test_recovery_covers_orphan_and_finalization_windows()
    test_complete_result_reconstruction_uses_bounded_journal_validation()
    test_complete_result_reconstruction_rejects_existing_portable_alias()
    test_recovery_always_correlates_and_validates_existing_results()
    test_completed_replay_requires_bound_journal_and_bundle()
    test_unrelated_operation_preserves_receipt_only_history()
    test_ten_concurrent_address_transactions_remain_consistent()
    print("All transaction tests passed.")


def test_canvas_structures_and_reference_paths_are_validated_before_writes() -> None:
    import copy

    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        vault = make_vault(base / "vault")
        (vault / "wiki/Existing.md").write_text("# Existing\n")
        (base / "outside.md").write_text("private\n")
        (vault / "wiki/Alias.md").symlink_to(base / "outside.md")
        if hasattr(os, "mkfifo"):
            os.mkfifo(vault / "wiki/Pipe.md")
        canvas_path = "wiki/canvases/board.canvas"
        document = {
            "custom": {"keep": [3, 2, 1]},
            "nodes": [
                {"id": "first", "type": "file", "file": "wiki/Existing.md", "subpath": "#Existing", "x": 0, "y": 0, "width": 200, "height": 100, "vendor": True},
                {"id": "second", "type": "text", "text": "Hello", "x": -300, "y": 0, "width": 200, "height": 100},
            ],
            "edges": [{"id": "edge", "fromNode": "first", "toNode": "second", "custom": 9}],
        }
        invalid = []
        for value in ("not json", "[]", '{"nodes":[],"nodes":[],"edges":[]}'):
            invalid.append(value)
        for field, value in (("id", "second"), ("type", "unknown"), ("width", 0), ("height", True), ("x", float("inf")), ("file", "../outside.md"), ("file", "/tmp/outside.md"), ("file", "~/outside.md"), ("file", "wiki/Missing.md"), ("file", "wiki/Alias.md"), ("file", "C:/outside.md"), ("file", "wiki/Existing.md#Existing")):
            candidate = copy.deepcopy(document)
            candidate["nodes"][0][field] = value
            invalid.append(json.dumps(candidate))
        for field, value in (("toNode", "absent"), ("id", "first"), ("toSide", "diagonal"), ("fromEnd", "circle")):
            candidate = copy.deepcopy(document)
            candidate["edges"][0][field] = value
            invalid.append(json.dumps(candidate))
        for node in (
            {"id": "third", "type": "group", "label": 1},
            {"id": "third", "type": "group", "background": "../outside.md"},
            {"id": "third", "type": "group", "backgroundStyle": "stretch"},
            {"id": "third", "type": "link", "url": "http://example.org"},
            {"id": "third", "type": "link", "url": "https://user:secret@example.org"},
            {"id": "third", "type": "link", "url": "https://example.org/?api_key=private"},
        ):
            candidate = copy.deepcopy(document)
            candidate["nodes"].append({"x": 0, "y": 200, "width": 200, "height": 100, **node})
            invalid.append(json.dumps(candidate))
        for content in invalid:
            try:
                inspect_bundle(vault, bundle("invalid-canvas", [{"path": canvas_path, "mode": "create", "content": content}], operation_type="canvas"))
            except TransactionValidationError as exc:
                assert exc.code == "INVALID_CANVAS", (exc.code, str(exc), content)
            else:
                raise AssertionError(f"invalid canvas accepted: {content}")
            assert not (vault / canvas_path).exists()
        for path in ("wiki", "wiki/Pipe.md") if hasattr(os, "mkfifo") else ("wiki",):
            candidate = copy.deepcopy(document)
            candidate["nodes"][0]["file"] = path
            try:
                inspect_bundle(vault, bundle("nonregular-canvas-target", [{"path": canvas_path, "mode": "create", "content": json.dumps(candidate)}], operation_type="canvas"))
            except TransactionValidationError as exc:
                assert exc.code == "INVALID_CANVAS"
            else:
                raise AssertionError("Canvas references must reject nonregular files")
        content = json.dumps(document, indent=1) + "\n"
        apply_bundle(vault, bundle("valid-canvas-structure", [{"path": canvas_path, "mode": "create", "content": content}], operation_type="canvas"))
        assert (vault / canvas_path).read_text() == content
        restored = json.loads((vault / canvas_path).read_text())
        assert restored == document
        assert [node["id"] for node in restored["nodes"]] == ["first", "second"]


def test_base_checks_report_the_supported_validation_depth() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        path = "wiki/bases/Board.base"
        operation = bundle("base-check-depth", [{"path": path, "mode": "create", "content": "views: []\n"}], operation_type="base")
        plan = inspect_bundle(vault, operation)
        assert plan["artifact_checks"][path] == "utf8-and-controls-only; native-yaml-and-formulas-unverified"
        operation["writes"][0]["content"] = "views: []\x00\n"
        try:
            inspect_bundle(vault, operation)
        except TransactionValidationError as exc:
            assert exc.code == "INVALID_BASE"
        else:
            raise AssertionError("binary controls must be rejected before a Base write")


def test_legacy_canvas_content_stays_recoverable() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        original_validator = transaction_module._validate_native_artifact
        transaction_module._validate_native_artifact = lambda *args, **kwargs: None
        try:
            apply_bundle(vault, bundle("legacy-unvalidated-canvas", [{"path": "wiki/canvases/legacy.canvas", "mode": "create", "content": "historically accepted content"}], operation_type="canvas"))
        finally:
            transaction_module._validate_native_artifact = original_validator
        result = apply_bundle(vault, bundle("after-legacy-canvas", [{"path": "wiki/Later.md", "mode": "create", "content": "# Later\n"}]))
        assert result["changed_paths"] == ["wiki/Later.md"]
        assert (vault / "wiki/canvases/legacy.canvas").read_text() == "historically accepted content"


def test_remove_operation_closes_directory_descriptors_before_rmdir() -> None:
    if not transaction_module._supports_confined_dirfd():
        return
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        with MutationLock(vault) as mutation_lock:
            with transaction_module._RuntimeStore.from_lock(
                mutation_lock, create=True
            ) as runtime:
                operation = runtime.open_operation("close-before-rmdir", create=True)
                assert operation is not None
                with operation:
                    backups_fd = operation.open_backups(create=True)
                    assert backups_fd is not None
                    events: list[tuple[str, int, int | None, set[int]]] = []
                    closed_fds: set[int] = set()
                    opened_child_fds: list[int] = []
                    original_rmdir = transaction_module.os.rmdir
                    original_close = transaction_module.os.close
                    original_open_dir = transaction_module._open_runtime_directory_at

                    def observed_open_dir(parent_fd, name, *, create):
                        fd = original_open_dir(parent_fd, name, create=create)
                        if name == "backups":
                            opened_child_fds.append(fd)
                        return fd

                    def observed_close(fd):
                        closed_fds.add(fd)
                        return original_close(fd)

                    def observed_rmdir(path, *args, **kwargs):
                        events.append(
                            (str(path), operation.fd, operation.backups_fd, set(closed_fds))
                        )
                        return original_rmdir(path, *args, **kwargs)

                    transaction_module._open_runtime_directory_at = observed_open_dir
                    transaction_module.os.close = observed_close
                    transaction_module.os.rmdir = observed_rmdir
                    try:
                        runtime.remove_operation(operation)
                    finally:
                        transaction_module._open_runtime_directory_at = original_open_dir
                        transaction_module.os.close = original_close
                        transaction_module.os.rmdir = original_rmdir
                    assert operation.fd == -1
                    assert operation.backups_fd is None
                    assert opened_child_fds, "expected backups child_fd to be opened"
                    backups_events = [e for e in events if e[0] == "backups"]
                    op_events = [e for e in events if e[0] == "close-before-rmdir"]
                    assert backups_events and backups_events[0][2] is None, events
                    assert all(fd in backups_events[0][3] for fd in opened_child_fds), (
                        opened_child_fds,
                        backups_events,
                    )
                    assert op_events and op_events[0][1] == -1 and op_events[0][2] is None, events


def test_completed_history_recovery_skips_backup_reads_and_alias_scans() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        (vault / "wiki/Note.md").write_text("v0\n", encoding="utf-8")
        for index in range(1, 6):
            current_hash = sha256_file(vault / "wiki/Note.md")
            apply_bundle(
                vault,
                bundle(
                    f"hist-{index:03d}",
                    [{"path": "wiki/Note.md", "mode": "replace", "content": f"v{index}\n"}],
                    {"wiki/Note.md": current_hash},
                ),
            )

        backup_reads = 0
        alias_checks = 0
        original_read_backup = transaction_module._read_recovery_backup_at
        original_alias_check = transaction_module._assert_no_existing_portable_alias

        def counting_backup(*args, **kwargs):
            nonlocal backup_reads
            backup_reads += 1
            return original_read_backup(*args, **kwargs)

        def counting_alias(*args, **kwargs):
            nonlocal alias_checks
            alias_checks += 1
            return original_alias_check(*args, **kwargs)

        transaction_module._read_recovery_backup_at = counting_backup
        transaction_module._assert_no_existing_portable_alias = counting_alias
        try:
            with MutationLock(vault) as mutation_lock:
                assert recover_incomplete(vault, mutation_lock=mutation_lock) == []
        finally:
            transaction_module._read_recovery_backup_at = original_read_backup
            transaction_module._assert_no_existing_portable_alias = original_alias_check
        assert backup_reads == 0, f"expected 0 backup reads for completed ops, got {backup_reads}"
        assert alias_checks == 0, f"expected 0 alias scans for completed ops, got {alias_checks}"


def test_prune_transactions_skips_active_and_pending_checkpoints_and_unbricks_cap() -> None:
    from claude_obsidian.transaction import prune_transactions

    with tempfile.TemporaryDirectory() as td:
        vault = make_vault(Path(td) / "vault")
        tx = vault / ".vault-meta/transactions"
        tx.mkdir(parents=True)
        for index in range(12):
            op = tx / f"done-{index:03d}"
            op.mkdir()
            (op / "journal.json").write_text(
                json.dumps(
                    {
                        "state": "complete",
                        "completed_epoch": 1000 + index,
                    }
                ),
                encoding="utf-8",
            )
            (op / "changed-paths.json").write_text(
                json.dumps({"schema": "claude-obsidian.transaction-result.v1"}),
                encoding="utf-8",
            )
        # Complete journal missing changed-paths.json (crashed before receipt) must NOT be pruned.
        missing_receipt = tx / "missing-receipt-op"
        missing_receipt.mkdir()
        (missing_receipt / "journal.json").write_text(
            json.dumps({"state": "complete", "completed_epoch": 50}),
            encoding="utf-8",
        )
        # Active operation and pending checkpoint operation must NEVER be pruned.
        active = tx / "active-op"
        active.mkdir()
        (active / "journal.json").write_text(
            json.dumps({"state": "applying", "started_epoch": 500}),
            encoding="utf-8",
        )
        pending_cp = tx / "pending-cp-op"
        pending_cp.mkdir()
        (pending_cp / "journal.json").write_text(
            json.dumps({"state": "complete", "completed_epoch": 100}),
            encoding="utf-8",
        )
        (pending_cp / "changed-paths.json").write_text(
            json.dumps({"schema": "claude-obsidian.transaction-result.v1"}),
            encoding="utf-8",
        )
        (pending_cp / "checkpoint.pending.json").write_text(
            json.dumps({"schema": "claude-obsidian.checkpoint-pending.v1"}),
            encoding="utf-8",
        )

        # One member of a group checkpoint can be finished while another is not;
        # its marker still protects it.
        (pending_cp / "checkpoint.json").write_text("{}", encoding="utf-8")

        # Simulate a vault already past MAX_TRANSACTION_RUNTIME_ENTRIES (e.g., cap=5).
        original_cap = transaction_module.MAX_TRANSACTION_RUNTIME_ENTRIES
        transaction_module.MAX_TRANSACTION_RUNTIME_ENTRIES = 5
        try:
            preview = prune_transactions(vault, keep_last=2, apply=False)
            assert preview["status"] == "dry-run"
            assert preview["prunable_count"] == 10
            assert preview["pruned_count"] == 0
            assert preview["retained_count"] == 5

            applied = prune_transactions(vault, keep_last=2, apply=True, approve=lambda names: None)
            assert applied["status"] == "pruned"
            assert applied["pruned_count"] == 10
            assert applied["retained_count"] == 5
        finally:
            transaction_module.MAX_TRANSACTION_RUNTIME_ENTRIES = original_cap

        remaining = sorted(p.name for p in tx.iterdir() if p.is_dir())
        assert remaining == [
            "active-op",
            "done-010",
            "done-011",
            "missing-receipt-op",
            "pending-cp-op",
        ], remaining

        # Malformed active-transactions.json must fall back cleanly instead of bricking apply_bundle.
        (vault / ".vault-meta/active-transactions.json").write_text(
            json.dumps({"schema": "claude-obsidian.active-transactions.v1", "active": ["../bad"]}),
            encoding="utf-8",
        )
        with MutationLock(vault) as lock:
            with transaction_module._RuntimeStore.from_lock(lock, create=False) as runtime:
                assert runtime.read_active_state() is None


def test_validate_markdown_accepts_crlf_empty_eof_and_yaml_ellipsis() -> None:
    valid_samples = (
        "---\r\ntitle: CRLF\r\n---\r\n\r\n# Body\r\n",
        "---\n---\n\n# Empty frontmatter\n",
        "---\ntitle: EOF\n---",
        "---\ntitle: Ellipsis\n...\n# Body\n",
    )
    for sample in valid_samples:
        transaction_module._validate_markdown(sample.encode("utf-8"), "wiki/Test.md")

    for broken in ("---\ntitle: Unterminated\n# No close\n",):
        try:
            transaction_module._validate_markdown(broken.encode("utf-8"), "wiki/Bad.md")
        except TransactionValidationError as exc:
            assert exc.code == "INVALID_MARKDOWN"
        else:
            raise AssertionError(f"expected INVALID_MARKDOWN for {broken!r}")


def test_lock_helpers_handle_boot_id_flock_held_permission_error_and_sigterm_guard() -> None:
    import signal
    from unittest import mock
    from claude_obsidian import locks as locks_module

    # PermissionError on os.kill must return None (unknown), never False (dead).
    with mock.patch.object(locks_module.os, "kill", side_effect=PermissionError):
        assert locks_module.process_alive(12345) is None

    now = time.time()
    with tempfile.TemporaryDirectory() as td:
        root_dir = Path(td)
        dir_fd = os.open(root_dir, os.O_RDONLY)
        try:
            st = os.fstat(dir_fd)
            # Rebooted boot_id reaps immediately on a verified local FS even when age < stale_after.
            with (
                mock.patch.object(locks_module, "host_boot_id", return_value="new-boot-id"),
                mock.patch.object(locks_module, "is_local_kernel_filesystem", return_value=True),
            ):
                reap_boot = locks_module.may_reap_lock_owner(
                    {
                        "host": socket.gethostname(),
                        "pid": 999999,
                        "started_epoch": now - 1.0,
                        "boot_id": "old-boot-id",
                        "flock_held": True,
                        "root_dev": int(st.st_dev),
                        "root_ino": int(st.st_ino),
                    },
                    now=now,
                    lock_fd=dir_fd,
                    stale_after=3600.0,
                    force_stale_lock=False,
                    root_fd=dir_fd,
                    caller_holds_flock=True,
                )
                assert reap_boot is True

            # Rebooted boot_id on a remote/cloud mount (local_fs=False) does NOT fast-reap.
            with (
                mock.patch.object(locks_module, "host_boot_id", return_value="new-boot-id"),
                mock.patch.object(locks_module, "is_local_kernel_filesystem", return_value=False),
            ):
                reap_boot_remote = locks_module.may_reap_lock_owner(
                    {
                        "host": socket.gethostname(),
                        "pid": 999999,
                        "started_epoch": now - 1.0,
                        "boot_id": "old-boot-id",
                        "flock_held": True,
                    },
                    now=now,
                    lock_fd=dir_fd,
                    stale_after=3600.0,
                    force_stale_lock=False,
                    root_fd=dir_fd,
                    caller_holds_flock=True,
                    alive_checker=lambda _pid: False,
                )
                assert reap_boot_remote is False

            # Malformed owner.json ({}) can still be reaped with force_stale_lock once past stale_after.
            assert (
                locks_module.may_reap_lock_owner(
                    {},
                    now=now + 100.0,
                    lock_fd=dir_fd,
                    stale_after=10.0,
                    force_stale_lock=True,
                )
                is True
            )

            # Same-boot flock_held on verified local_fs reaps immediately even when age < stale_after.
            with (
                mock.patch.object(locks_module, "host_boot_id", return_value="same-boot-id"),
                mock.patch.object(locks_module, "is_local_kernel_filesystem", return_value=True),
            ):
                reap_flock = locks_module.may_reap_lock_owner(
                    {
                        "host": socket.gethostname(),
                        "pid": 999999,
                        "started_epoch": now - 1.0,
                        "boot_id": "same-boot-id",
                        "flock_held": True,
                        "root_dev": int(st.st_dev),
                        "root_ino": int(st.st_ino),
                    },
                    now=now,
                    lock_fd=dir_fd,
                    stale_after=3600.0,
                    force_stale_lock=False,
                    root_fd=dir_fd,
                    caller_holds_flock=True,
                )
                assert reap_flock is True

            # Remote/FUSE filesystem (local_fs=False) with same boot_id does NOT reap early without force.
            with (
                mock.patch.object(locks_module, "host_boot_id", return_value="same-boot-id"),
                mock.patch.object(locks_module, "is_local_kernel_filesystem", return_value=False),
            ):
                reap_remote = locks_module.may_reap_lock_owner(
                    {
                        "host": socket.gethostname(),
                        "pid": 999999,
                        "started_epoch": now - 1.0,
                        "boot_id": "same-boot-id",
                        "flock_held": True,
                        "root_dev": int(st.st_dev),
                        "root_ino": int(st.st_ino),
                    },
                    now=now,
                    lock_fd=dir_fd,
                    stale_after=3600.0,
                    force_stale_lock=False,
                    root_fd=dir_fd,
                    caller_holds_flock=True,
                    alive_checker=lambda _pid: False,
                )
                assert reap_remote is False
        finally:
            os.close(dir_fd)

    # Nested guard_termination preserves outer handler safely and raises TerminationRequested.
    if hasattr(signal, "SIGTERM"):
        before = signal.getsignal(signal.SIGTERM)
        with locks_module.guard_termination():
            with locks_module.guard_termination():
                active_handler = signal.getsignal(signal.SIGTERM)
                try:
                    active_handler(signal.SIGTERM, None)
                except locks_module.TerminationRequested:
                    pass
                else:
                    raise AssertionError("SIGTERM guard did not raise TerminationRequested")
        assert signal.getsignal(signal.SIGTERM) is before


def test_audit_remediation_invariants_for_address_requests_content_file_prune_and_rollback() -> None:
    from claude_obsidian import locks as locks_module
    from claude_obsidian.transaction import prune_transactions

    # HIGH-1: local filesystem detection works on this host (including Linux Btrfs & tmpfs).
    if sys.platform.startswith("linux"):
        fd = os.open(Path(__file__).resolve().parent, os.O_RDONLY)
        try:
            assert locks_module.is_local_kernel_filesystem(fd) is True
        finally:
            os.close(fd)

    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        vault = make_vault(base / "vault")

        # VULN-012: prune_transactions(apply=False) is strictly read-only on fresh vault.
        ro_prune = prune_transactions(vault, keep_last=2, apply=False)
        assert ro_prune["status"] == "noop"
        assert not (vault / ".vault-meta").exists()

        # CRIT-2: address_requests cannot target non-wiki/.md paths like .raw/s.md.
        bad_addr_bundle = {
            "schema": BUNDLE_SCHEMA,
            "operation_id": "bad-addr-req",
            "operation_type": "ingest",
            "expected_hashes": {".raw/s.md": None},
            "writes": [
                {
                    "path": ".raw/s.md",
                    "mode": "create",
                    "content": "---\ntitle: Raw\n---\n# Raw\n",
                }
            ],
            "address_requests": [{"path": ".raw/s.md", "prefix": "c"}],
        }
        try:
            inspect_bundle(vault, bad_addr_bundle)
        except TransactionValidationError as exc:
            assert exc.code == "INVALID_ADDRESS_REQUEST", exc.code
        else:
            raise AssertionError("non-wiki address_requests must fail")

        # VULN-002: address_requests with content_file still requires matching sha256.
        draft = base / "draft.md"
        draft.write_text("---\ntitle: Draft\n---\n# Draft\n", encoding="utf-8")
        no_hash_bundle = {
            "schema": BUNDLE_SCHEMA,
            "operation_id": "addr-no-hash",
            "operation_type": "ingest",
            "expected_hashes": {"wiki/concepts/Draft.md": None},
            "writes": [
                {
                    "path": "wiki/concepts/Draft.md",
                    "mode": "create",
                    "content_file": str(draft),
                }
            ],
            "address_requests": [{"path": "wiki/concepts/Draft.md", "prefix": "c"}],
        }
        try:
            inspect_bundle(vault, no_hash_bundle)
        except TransactionValidationError as exc:
            assert exc.code == "CONTENT_HASH_REQUIRED", exc.code
        else:
            raise AssertionError("content_file in address_requests must require sha256")

        wrong_hash_bundle = json.loads(json.dumps(no_hash_bundle))
        wrong_hash_bundle["writes"][0]["sha256"] = "0" * 64
        try:
            inspect_bundle(vault, wrong_hash_bundle)
        except TransactionValidationError as exc:
            assert exc.code == "CONTENT_HASH_MISMATCH", exc.code
        else:
            raise AssertionError("content_file in address_requests must verify sha256")

        # VULN-003: relative content_file rejects '..' traversal and intermediate symlink dirs.
        bdir = base / "bdir"
        bdir.mkdir()
        outside = base / "outside"
        outside.mkdir()
        secret = outside / "secret.md"
        secret.write_text("# Secret\n", encoding="utf-8")
        (bdir / "linkdir").symlink_to(outside, target_is_directory=True)
        for rel_cf, expected_code in (
            ("../outside/secret.md", "CONTENT_FILE_TRAVERSAL"),
            ("linkdir/secret.md", "CONTENT_FILE_SYMLINK"),
        ):
            bfile = bdir / "bundle.json"
            bfile.write_text(
                json.dumps(
                    {
                        "schema": BUNDLE_SCHEMA,
                        "operation_id": f"cf-{expected_code.lower()}",
                        "operation_type": "generic",
                        "expected_hashes": {"wiki/X.md": None},
                        "writes": [
                            {
                                "path": "wiki/X.md",
                                "mode": "create",
                                "content_file": rel_cf,
                                "sha256": sha256_file(secret),
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            try:
                inspect_bundle(vault, bfile)
            except TransactionValidationError as exc:
                assert exc.code == expected_code, (rel_cf, exc.code)
            else:
                raise AssertionError(f"expected {expected_code} for {rel_cf}")

        # HIGH-2: clean rollback clears operation_id from active-transactions.json.
        rb_bundle = bundle(
            "clean-rollback-clears-active",
            [
                {"path": "wiki/R1.md", "mode": "create", "content": "# R1\n"},
                {"path": "wiki/R2.md", "mode": "create", "content": "# R2\n"},
            ],
        )
        try:
            apply_bundle(vault, rb_bundle, fail_after=1)
        except RuntimeError:
            pass
        else:
            raise AssertionError("expected injected failure")
        active_doc = json.loads(
            (vault / ".vault-meta/active-transactions.json").read_text(encoding="utf-8")
        )
        assert "clean-rollback-clears-active" not in active_doc["active"], active_doc

        # WSL2 DrvFs/SMB lock release safety: lock_fd must be closed before os.rmdir().
        real_rmdir = transaction_module.os.rmdir
        saw_closed_before_rmdir = False
        lock = MutationLock(vault)
        lock.acquire()
        observed_lock_fd = lock._lock_fd
        assert observed_lock_fd is not None

        def checking_rmdir(path, *, dir_fd=None):
            nonlocal saw_closed_before_rmdir
            if path == "mutation.lock":
                assert lock._lock_fd is None, "lock_fd must be closed before os.rmdir"
                saw_closed_before_rmdir = True
            return real_rmdir(path, dir_fd=dir_fd)

        transaction_module.os.rmdir = checking_rmdir
        try:
            lock.release()
        finally:
            transaction_module.os.rmdir = real_rmdir
        assert saw_closed_before_rmdir

        # CLI catches TerminationRequested cleanly with POSIX 128 + SIGTERM exit code.
        import signal as signal_mod
        from claude_obsidian import cli as cli_module
        from claude_obsidian.errors import TerminationRequested

        orig_build_parser = cli_module.build_parser

        class _SigtermParser:
            def parse_args(self, _argv=None):
                class _NS:
                    @staticmethod
                    def handler(_args):
                        raise TerminationRequested("SIGTERM received")

                return _NS()

        cli_module.build_parser = lambda: _SigtermParser()
        try:
            rc = cli_module.main(["doctor"])
            assert rc == 128 + int(getattr(signal_mod, "SIGTERM", 15)), rc
        finally:
            cli_module.build_parser = orig_build_parser


def test_lock_start_ticks_and_nonlocal_fstatfs_rejection() -> None:
    from unittest import mock
    from claude_obsidian import locks as locks_module

    assert locks_module.process_start_ticks(0) is None
    assert locks_module.process_start_ticks(-5) is None

    if sys.platform.startswith("linux"):
        my_ticks = locks_module.process_start_ticks(os.getpid())
        assert isinstance(my_ticks, int) and not isinstance(my_ticks, bool) and my_ticks > 0

        now = time.time()
        with tempfile.TemporaryDirectory() as td:
            dir_fd = os.open(td, os.O_RDONLY)
            try:
                base_owner = {
                    "host": socket.gethostname(),
                    "pid": os.getpid(),
                    "started_epoch": now - 600.0,
                    "boot_id": locks_module.host_boot_id(),
                    "pid_ns": locks_module.current_pid_namespace(),
                    "flock_held": False,
                }
                # Matching start ticks keeps a live owner protected even past stale_after.
                assert (
                    locks_module.may_reap_lock_owner(
                        {**base_owner, "pid_start_ticks": my_ticks},
                        now=now,
                        lock_fd=dir_fd,
                        stale_after=60.0,
                        force_stale_lock=False,
                    )
                    is False
                )
                # Mismatched start ticks proves the PID was recycled and allows reaping.
                assert (
                    locks_module.may_reap_lock_owner(
                        {**base_owner, "pid_start_ticks": my_ticks + 1},
                        now=now,
                        lock_fd=dir_fd,
                        stale_after=60.0,
                        force_stale_lock=False,
                    )
                    is True
                )
                # Non-local Linux fstatfs magics (FUSE, 9p/DrvFs, NFS, SMB2, unknown) fail closed.
                for remote_magic in (0x65735546, 0x01021997, 0x6969, 0xFE534D42, 0xDEADBEEF):
                    with mock.patch.object(
                        locks_module, "_linux_fstatfs_magic", return_value=remote_magic
                    ):
                        assert locks_module.is_local_kernel_filesystem(dir_fd) is False, hex(
                            remote_magic
                        )
            finally:
                os.close(dir_fd)

    # Darwin fstatfs type checks accept local APFS/HFS and reject network/FUSE/unknown types.
    with mock.patch.object(locks_module.sys, "platform", "darwin"):
        with mock.patch.object(locks_module, "_darwin_fstatfs_type", return_value="apfs"):
            assert locks_module.is_local_kernel_filesystem(0) is True
        for remote_type in ("smbfs", "nfs", "macfuse", "osxfuse", None):
            with mock.patch.object(
                locks_module, "_darwin_fstatfs_type", return_value=remote_type
            ):
                assert locks_module.is_local_kernel_filesystem(0) is False, remote_type


if __name__ == "__main__":
    main()
