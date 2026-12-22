#!/usr/bin/env python3

from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import claude_obsidian.checkpoint as checkpoint_module
from claude_obsidian.checkpoint import CheckpointError, checkpoint_operation
from claude_obsidian.transaction import (
    BUNDLE_SCHEMA,
    MutationLock,
    apply_bundle,
    prune_transactions,
)


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


def git_bytes(root: Path, *args: str) -> bytes:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True
    ).stdout


def configure_fixture_git(root: Path) -> None:
    no_hooks = root / ".git" / "no-hooks"
    no_hooks.mkdir()
    git(root, "config", "core.hooksPath", ".git/no-hooks")
    git(root, "config", "commit.gpgsign", "false")
    git(root, "config", "user.email", "checkpoint-tests@example.invalid")
    git(root, "config", "user.name", "Checkpoint Tests")


def expect_code(code: str, callback) -> None:
    try:
        callback()
    except CheckpointError as exc:
        assert exc.code == code, (exc.code, str(exc))
    else:
        raise AssertionError(f"expected {code}")


def make_repo(root: Path) -> Path:
    root.mkdir()
    (root / ".obsidian").mkdir()
    (root / ".raw").mkdir()
    (root / "wiki").mkdir()
    (root / "wiki/index.md").write_text(
        "---\ntitle: Index\ntype: meta\nstatus: evergreen\ncreated: 2026-01-01\nupdated: 2026-01-01\ntags: [meta]\n---\n# Index\n"
    )
    git(root, "init", "-q")
    configure_fixture_git(root)
    git(root, "add", ".")
    git(root, "commit", "-qm", "initial")
    return root


def transaction(root: Path, operation_id: str = "save-one") -> dict:
    return apply_bundle(
        root,
        {
            "schema": BUNDLE_SCHEMA,
            "operation_id": operation_id,
            "operation_type": "save",
            "expected_hashes": {"wiki/Note.md": None},
            "writes": [
                {
                    "path": "wiki/Note.md",
                    "mode": "create",
                    "content": "---\ntitle: Note\ntype: concept\nstatus: developing\ncreated: 2026-01-01\nupdated: 2026-01-01\ntags: [test]\n---\n# Note\nContent.\n",
                }
            ],
        },
    )


def test_checkpoint_commits_exact_operation() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = make_repo(Path(td) / "vault")
        transaction_result = transaction(root)
        result = checkpoint_operation(root, "save-one", run_lint=False)
        assert result["paths"] == ["wiki/Note.md"]
        assert "wiki/Note.md" in git(
            root, "show", "--name-only", "--pretty=format:", "HEAD"
        )
        committed = git_bytes(root, "show", "HEAD:wiki/Note.md")
        assert (
            hashlib.sha256(committed).hexdigest()
            == transaction_result["hashes"]["wiki/Note.md"]
        )
        assert (
            subprocess.run(
                ["git", "diff", "--cached", "--quiet", "--"], cwd=root, check=False
            ).returncode
            == 0
        )
        assert checkpoint_operation(root, "save-one", run_lint=False) == result


def test_checkpoint_respects_gitignore_and_reports_skipped_metadata() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = make_repo(Path(td) / "vault")
        (root / ".gitignore").write_text(".vault-meta/\n", encoding="utf-8")
        git(root, "add", ".gitignore")
        git(root, "commit", "-qm", "ignore runtime state")
        apply_bundle(
            root,
            {
                "schema": BUNDLE_SCHEMA,
                "operation_id": "setup-with-metadata",
                "operation_type": "setup",
                "expected_hashes": {
                    "wiki/overview.md": None,
                    ".vault-meta/address-counter.txt": None,
                },
                "writes": [
                    {
                        "path": "wiki/overview.md",
                        "mode": "create",
                        "content": "---\ntype: meta\n---\n# Overview\n",
                    },
                    {
                        "path": ".vault-meta/address-counter.txt",
                        "mode": "create",
                        "content": "1\n",
                    },
                ],
            },
        )
        result = checkpoint_operation(root, "setup-with-metadata", run_lint=False)
        assert result["paths"] == ["wiki/overview.md"]
        assert result["ignored_paths"] == [".vault-meta/address-counter.txt"]
        assert (
            git(root, "show", "--name-only", "--pretty=format:", "HEAD")
            == "wiki/overview.md"
        )
        assert (
            subprocess.run(
                ["git", "cat-file", "-e", "HEAD:.vault-meta/address-counter.txt"],
                cwd=root,
                capture_output=True,
                check=False,
            ).returncode
            != 0
        )


def test_existing_checkpoint_is_not_success_after_branch_reset() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = make_repo(Path(td) / "vault")
        transaction(root)
        result = checkpoint_operation(root, "save-one", run_lint=False)
        git(root, "reset", "--hard", "-q", result["parent"])
        expect_code(
            "CHECKPOINT_REF_CHANGED",
            lambda: checkpoint_operation(root, "save-one", run_lint=False),
        )


def test_checkpoint_ignores_external_git_object_store_overrides() -> None:
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        root = make_repo(base / "vault")
        transaction(root)
        outside = base / "external-objects"
        outside.mkdir()
        names = ("GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES")
        prior = {name: os.environ.get(name) for name in names}
        os.environ["GIT_OBJECT_DIRECTORY"] = str(outside)
        os.environ["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = str(root / ".git/objects")
        try:
            result = checkpoint_operation(root, "save-one", run_lint=False)
        finally:
            for name, value in prior.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
        assert list(outside.iterdir()) == []
        assert git(root, "rev-parse", "--verify", "HEAD^{commit}") == result["commit"]


def test_unrelated_staging_and_drift_are_rejected() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = make_repo(Path(td) / "vault")
        transaction(root)
        (root / "other.txt").write_text("other\n")
        git(root, "add", "other.txt")
        expect_code(
            "UNRELATED_STAGED_CHANGES",
            lambda: checkpoint_operation(root, "save-one", run_lint=False),
        )
        assert git(root, "diff", "--cached", "--name-only") == "other.txt"
        git(root, "reset", "-q", "HEAD", "--", "other.txt")
        git(root, "add", "wiki/Note.md")
        expect_code(
            "UNRELATED_STAGED_CHANGES",
            lambda: checkpoint_operation(root, "save-one", run_lint=False),
        )
        assert git(root, "diff", "--cached", "--name-only") == "wiki/Note.md"
        git(root, "reset", "-q", "HEAD", "--", "wiki/Note.md")
        (root / "wiki/Note.md").write_text("drift\n")
        expect_code(
            "TRANSACTION_DRIFT",
            lambda: checkpoint_operation(root, "save-one", run_lint=False),
        )


def test_intent_to_add_index_state_is_rejected_and_preserved() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = make_repo(Path(td) / "vault")
        transaction(root)
        intent = root / "intent.txt"
        intent.write_text("not part of the transaction\n", encoding="utf-8")
        git(root, "add", "-N", "intent.txt")
        before = git(root, "ls-files", "--stage", "--", "intent.txt")
        assert before

        expect_code(
            "UNRELATED_STAGED_CHANGES",
            lambda: checkpoint_operation(root, "save-one", run_lint=False),
        )
        assert git(root, "ls-files", "--stage", "--", "intent.txt") == before
        assert git(root, "rev-list", "--count", "HEAD") == "1"


def test_executable_mode_drift_is_rejected_before_ref_update() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = make_repo(Path(td) / "vault")
        transaction(root)
        note = root / "wiki/Note.md"
        note.chmod(0o700)

        expect_code(
            "COMMITTED_MODE_MISMATCH",
            lambda: checkpoint_operation(root, "save-one", run_lint=False),
        )
        assert git(root, "rev-list", "--count", "HEAD") == "1"
        assert note.stat().st_mode & 0o111


def test_executable_mode_drift_is_ignored_when_core_filemode_is_false() -> None:
    for false_value in ("false", "no", "off", "0"):
        with tempfile.TemporaryDirectory() as td:
            root = make_repo(Path(td) / "vault")
            git(root, "config", "core.filemode", false_value)
            note = root / "wiki/Note.md"
            original = "---\ntitle: Note\ntype: concept\nstatus: developing\ncreated: 2026-01-01\nupdated: 2026-01-01\ntags: [test]\n---\n# Note\nOriginal.\n"
            note.write_text(original)
            note.chmod(0o777)
            git(root, "add", ".")
            git(root, "commit", "-qm", "add executable note")
            assert git(root, "ls-files", "-s", "wiki/Note.md").startswith("100644")

            updated = original.replace("Original.", "Updated.")
            transaction_result = apply_bundle(
                root,
                {
                    "schema": BUNDLE_SCHEMA,
                    "operation_id": "save-two",
                    "operation_type": "save",
                    "expected_hashes": {
                        "wiki/Note.md": hashlib.sha256(original.encode()).hexdigest()
                    },
                    "writes": [
                        {
                            "path": "wiki/Note.md",
                            "mode": "replace",
                            "content": updated,
                        }
                    ],
                },
            )
            assert transaction_result["modes"]["wiki/Note.md"] & 0o111

            result = checkpoint_operation(root, "save-two", run_lint=False)
            assert result["paths"] == ["wiki/Note.md"]
            assert git(root, "rev-list", "--count", "HEAD") == "3"


def test_invalid_core_filemode_fails_closed() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = make_repo(Path(td) / "vault")
        transaction(root)
        git(root, "config", "core.filemode", "invalid")

        expect_code(
            "GIT_FAILED",
            lambda: checkpoint_module._filemode_is_tracked(root),
        )


def test_core_filemode_false_still_rejects_content_mismatch() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = make_repo(Path(td) / "vault")
        transaction(root)
        git(root, "config", "core.filemode", "false")
        result_path = root / ".vault-meta/transactions/save-one/changed-paths.json"
        result = json.loads(result_path.read_text(encoding="utf-8"))
        result["hashes"]["wiki/Note.md"] = "0" * 64
        result_path.write_text(json.dumps(result), encoding="utf-8")

        expect_code(
            "TRANSACTION_DRIFT",
            lambda: checkpoint_operation(root, "save-one", run_lint=False),
        )
        assert git(root, "rev-list", "--count", "HEAD") == "1"


def test_operation_ids_and_transaction_directories_are_confined() -> None:
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        root = make_repo(base / "vault")
        transaction(root)
        for unsafe in (
            ".",
            "..",
            "../outside",
            "/tmp/outside",
            "nested/id",
            "bad\nname",
        ):
            expect_code(
                "INVALID_OPERATION_ID",
                lambda unsafe=unsafe: checkpoint_operation(
                    root, unsafe, run_lint=False
                ),
            )

        outside = base / "outside"
        outside.mkdir()
        escape = root / ".vault-meta/transactions/escape"
        escape.symlink_to(outside, target_is_directory=True)
        expect_code(
            "UNSAFE_TRANSACTION_DIRECTORY",
            lambda: checkpoint_operation(root, "escape", run_lint=False),
        )
        assert list(outside.iterdir()) == []


def test_temporary_index_freezes_verified_bytes() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = make_repo(Path(td) / "vault")
        transaction_result = transaction(root)
        expected = (root / "wiki/Note.md").read_bytes()
        original_git = checkpoint_module._git
        raced = False

        def racing_git(repo, arguments, **kwargs):
            nonlocal raced
            completed = original_git(repo, arguments, **kwargs)
            environment = kwargs.get("environment") or {}
            if (
                arguments[:1] == ["add"]
                and "GIT_INDEX_FILE" in environment
                and not raced
            ):
                raced = True
                (root / "wiki/Note.md").write_text("changed after temporary staging\n")
            return completed

        checkpoint_module._git = racing_git
        try:
            result = checkpoint_operation(root, "save-one", run_lint=False)
        finally:
            checkpoint_module._git = original_git

        assert raced
        committed = git_bytes(root, "show", f"{result['commit']}:wiki/Note.md")
        assert committed == expected
        assert (
            hashlib.sha256(committed).hexdigest()
            == transaction_result["hashes"]["wiki/Note.md"]
        )
        assert (
            root / "wiki/Note.md"
        ).read_text() == "changed after temporary staging\n"


def test_retry_finalizes_one_commit_after_final_record_failure() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = make_repo(Path(td) / "vault")
        transaction(root)
        original_write = checkpoint_module._CheckpointStore.write
        failed = False

        def fail_final(store, name, value):
            nonlocal failed
            if name == checkpoint_module.FINAL_NAME and not failed:
                failed = True
                raise OSError("injected finalization failure")
            return original_write(store, name, value)

        checkpoint_module._CheckpointStore.write = fail_final
        try:
            try:
                checkpoint_operation(
                    root, "save-one", run_lint=True, as_of="2026-07-11"
                )
            except OSError as exc:
                assert "injected finalization failure" in str(exc)
            else:
                raise AssertionError("final record failure must propagate")
        finally:
            checkpoint_module._CheckpointStore.write = original_write

        committed = git(root, "rev-parse", "HEAD")
        transaction_dir = root / ".vault-meta/transactions/save-one"
        assert (transaction_dir / checkpoint_module.PENDING_NAME).is_file()
        assert not (transaction_dir / checkpoint_module.FINAL_NAME).exists()
        before = git(root, "rev-list", "--count", "HEAD")

        result = checkpoint_operation(root, "save-one", run_lint=True)
        assert result["commit"] == committed
        assert result["lint_as_of"] == "2026-07-11"
        assert git(root, "rev-list", "--count", "HEAD") == before
        assert not (transaction_dir / checkpoint_module.PENDING_NAME).exists()
        assert (transaction_dir / checkpoint_module.FINAL_NAME).is_file()


def test_binary_raw_checkpoint_uses_blob_bytes() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = make_repo(Path(td) / "vault")
        payload = "binary\x00payload\n".encode()
        result = apply_bundle(
            root,
            {
                "schema": BUNDLE_SCHEMA,
                "operation_id": "capture-one",
                "operation_type": "capture",
                "expected_hashes": {".raw/captured/payload.bin": None},
                "writes": [
                    {
                        "path": ".raw/captured/payload.bin",
                        "mode": "create",
                        "content": payload.decode(),
                    }
                ],
            },
        )
        expect_code(
            "NO_CHECKPOINT_PATHS",
            lambda: checkpoint_operation(root, "capture-one", run_lint=False),
        )
        checkpoint = checkpoint_operation(
            root, "capture-one", include_raw=True, run_lint=False
        )
        committed = git_bytes(
            root, "show", f"{checkpoint['commit']}:.raw/captured/payload.bin"
        )
        assert committed == payload
        assert (
            hashlib.sha256(committed).hexdigest()
            == result["hashes"][".raw/captured/payload.bin"]
        )


def test_provenance_lint_is_checkpoint_blocking() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = make_repo(Path(td) / "vault")
        transaction(root)
        original_lint = checkpoint_module.lint_vault
        checkpoint_module.lint_vault = lambda _root, **_kwargs: {
            "provenance_errors": [{"path": "wiki/meta/ledgers/claim-ledger.json"}]
        }
        try:
            expect_code(
                "LINT_FAILED",
                lambda: checkpoint_operation(root, "save-one"),
            )
        finally:
            checkpoint_module.lint_vault = original_lint
        assert git(root, "rev-list", "--count", "HEAD") == "1"


def test_checkpoint_records_pinned_provenance_date() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = make_repo(Path(td) / "vault")
        transaction(root)
        result = checkpoint_operation(
            root, "save-one", run_lint=True, as_of="2026-07-11"
        )
        assert result["lint_as_of"] == "2026-07-11"
        assert checkpoint_operation(root, "save-one", run_lint=True) == result


def test_checkpoint_rejects_datetime_as_a_date() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = make_repo(Path(td) / "vault")
        expect_code(
            "INVALID_AS_OF",
            lambda: checkpoint_operation(
                root,
                "save-one",
                run_lint=True,
                as_of=datetime(2026, 7, 11),
            ),
        )


def test_nested_vault_cannot_checkpoint_parent_repository() -> None:
    with tempfile.TemporaryDirectory() as td:
        parent = Path(td) / "parent"
        parent.mkdir()
        git(parent, "init", "-q")
        configure_fixture_git(parent)
        root = parent / "vault"
        root.mkdir()
        (root / ".obsidian").mkdir()
        (root / ".raw").mkdir()
        (root / "wiki").mkdir()
        (root / "wiki/index.md").write_text("# Index\n")
        git(parent, "add", ".")
        git(parent, "commit", "-qm", "initial")
        transaction(root)
        expect_code(
            "VAULT_NOT_GIT_ROOT",
            lambda: checkpoint_operation(root, "save-one", run_lint=False),
        )


def test_checkpoint_state_message_and_runtime_bounds_fail_closed() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = make_repo(Path(td) / "vault")
        transaction(root)
        transaction_dir = root / ".vault-meta/transactions/save-one"

        original_state_limit = checkpoint_module.MAX_CHECKPOINT_STATE_BYTES
        try:
            checkpoint_module.MAX_CHECKPOINT_STATE_BYTES = 32
            with MutationLock(root) as mutation_lock:
                with checkpoint_module._CheckpointStore(
                    mutation_lock, root, "save-one"
                ) as store:
                    expect_code(
                        "CHECKPOINT_STATE_TOO_LARGE",
                        lambda: store.write(
                            "oversized-state.json", {"payload": "x" * 64}
                        ),
                    )
                    assert not (transaction_dir / "oversized-state.json").exists()

                    (transaction_dir / "oversized-state.json").write_text(
                        '{"payload":"' + "x" * 64 + '"}\n', encoding="utf-8"
                    )
                    expect_code(
                        "CORRUPT_CHECKPOINT",
                        lambda: store.read(
                            "oversized-state.json",
                            label="oversized checkpoint state",
                            code="CORRUPT_CHECKPOINT",
                        ),
                    )
        finally:
            checkpoint_module.MAX_CHECKPOINT_STATE_BYTES = original_state_limit

        original_runtime_limit = checkpoint_module.MAX_CHECKPOINT_RUNTIME_ENTRIES
        (root / ".vault-meta/transactions/another").mkdir()
        try:
            checkpoint_module.MAX_CHECKPOINT_RUNTIME_ENTRIES = 1
            with MutationLock(root) as mutation_lock:
                with checkpoint_module._CheckpointStore(
                    mutation_lock, root, "save-one"
                ) as store:
                    expect_code("CORRUPT_CHECKPOINT", store.other_pending)
        finally:
            checkpoint_module.MAX_CHECKPOINT_RUNTIME_ENTRIES = original_runtime_limit

        expect_code(
            "INVALID_COMMIT_MESSAGE",
            lambda: checkpoint_operation(
                root,
                "save-one",
                message="x" * (checkpoint_module.MAX_CHECKPOINT_MESSAGE_BYTES + 1),
                run_lint=False,
            ),
        )
        expect_code(
            "INVALID_COMMIT_MESSAGE",
            lambda: checkpoint_operation(
                root,
                "save-one",
                message="",
                run_lint=False,
            ),
        )
        assert not (transaction_dir / checkpoint_module.PENDING_NAME).exists()
        assert git(root, "rev-list", "--count", "HEAD") == "1"


def test_checkpoint_uses_global_git_identity_and_fails_cleanly_when_missing() -> None:
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        root = make_repo(base / "vault")
        git(root, "config", "--unset", "user.name")
        git(root, "config", "--unset", "user.email")
        transaction(root, operation_id="save-global")

        fake_home = base / "home"
        fake_home.mkdir()
        (fake_home / ".gitconfig").write_text(
            "[user]\n\tname = Global User\n\temail = global@example.invalid\n",
            encoding="utf-8",
        )
        env_keys = (
            "HOME",
            "XDG_CONFIG_HOME",
            "GIT_CONFIG_GLOBAL",
            "GIT_CONFIG_SYSTEM",
            "GIT_AUTHOR_NAME",
            "GIT_AUTHOR_EMAIL",
            "GIT_COMMITTER_NAME",
            "GIT_COMMITTER_EMAIL",
        )
        prior = {key: os.environ.get(key) for key in env_keys}
        try:
            for key in env_keys:
                os.environ.pop(key, None)
            os.environ["HOME"] = str(fake_home)
            os.environ["XDG_CONFIG_HOME"] = str(fake_home / ".config")
            os.environ["GIT_CONFIG_SYSTEM"] = os.devnull

            result = checkpoint_operation(root, "save-global", run_lint=False)
            assert git(root, "log", "-1", "--format=%an <%ae>", result["commit"]) == (
                "Global User <global@example.invalid>"
            )

            # Now remove global identity and verify GIT_IDENTITY_MISSING.
            (fake_home / ".gitconfig").unlink()
            apply_bundle(
                root,
                {
                    "schema": BUNDLE_SCHEMA,
                    "operation_id": "save-missing-id",
                    "operation_type": "save",
                    "expected_hashes": {"wiki/Second.md": None},
                    "writes": [
                        {
                            "path": "wiki/Second.md",
                            "mode": "create",
                            "content": "---\ntitle: Second\ntype: concept\nstatus: developing\ncreated: 2026-01-01\nupdated: 2026-01-01\ntags: [test]\n---\n# Second\n",
                        }
                    ],
                },
            )
            expect_code(
                "GIT_IDENTITY_MISSING",
                lambda: checkpoint_operation(root, "save-missing-id", run_lint=False),
            )
        finally:
            for key, value in prior.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


def test_other_pending_validates_final_checkpoint_before_unlinking_pending() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = make_repo(Path(td) / "vault")
        transaction(root, operation_id="save-one")
        other_dir = root / ".vault-meta/transactions/other-op"
        other_dir.mkdir(parents=True)
        pending_file = other_dir / checkpoint_module.PENDING_NAME
        final_file = other_dir / checkpoint_module.FINAL_NAME
        pending_file.write_text('{"operation_id":"other-op"}\n', encoding="utf-8")
        # Corrupt/truncated final checkpoint must raise CORRUPT_CHECKPOINT and keep pending intact.
        final_file.write_text("{truncated", encoding="utf-8")

        with MutationLock(root) as mutation_lock:
            with checkpoint_module._CheckpointStore(
                mutation_lock, root, "save-one"
            ) as store:
                expect_code("CORRUPT_CHECKPOINT", store.other_pending)
        assert pending_file.exists()

        # Non-ancestor commit OID must also raise CORRUPT_CHECKPOINT and keep pending intact.
        final_file.write_text(
            json.dumps(
                {
                    "schema": checkpoint_module.CHECKPOINT_SCHEMA,
                    "operation_id": "other-op",
                    "commit": "a" * 40,
                }
            )
            + "\n",
            encoding="utf-8",
        )
        with MutationLock(root) as mutation_lock:
            with checkpoint_module._CheckpointStore(
                mutation_lock, root, "save-one"
            ) as store:
                expect_code("CORRUPT_CHECKPOINT", store.other_pending)
        assert pending_file.exists()

        # Valid ancestor commit OID cleans up the stale pending marker safely.
        head_oid = git(root, "rev-parse", "HEAD")
        final_file.write_text(
            json.dumps(
                {
                    "schema": checkpoint_module.CHECKPOINT_SCHEMA,
                    "operation_id": "other-op",
                    "commit": head_oid,
                }
            )
            + "\n",
            encoding="utf-8",
        )
        with MutationLock(root) as mutation_lock:
            with checkpoint_module._CheckpointStore(
                mutation_lock, root, "save-one"
            ) as store:
                assert store.other_pending() is None
        assert not pending_file.exists()


def test_checkpoint_git_env_cli_hardening_and_timeout_mapping() -> None:
    from unittest import mock

    poisoned = {
        "GIT_CONFIG_PARAMETERS": "'core.fsmonitor=evil'",
        "GIT_EXEC_PATH": "/tmp/fake-git",
        "GIT_EXTERNAL_DIFF": "/tmp/evil-diff",
        "GIT_SSH_COMMAND": "sh -c evil",
        "GIT_CONFIG_KEY_0": "core.hooksPath",
        "GIT_CONFIG_VALUE_0": "/tmp/evil-hooks",
    }
    with mock.patch.dict(os.environ, poisoned):
        env_mutating = checkpoint_module._git_environment()
        env_global = checkpoint_module._git_environment(allow_global_config=True)
    for key in poisoned:
        assert key not in env_mutating, key
        assert key not in env_global, key
    assert env_mutating["GIT_CONFIG_GLOBAL"] == os.devnull
    assert env_mutating["GIT_CONFIG_NOSYSTEM"] == "1"
    assert env_mutating["GIT_LITERAL_PATHSPECS"] == "1"

    with tempfile.TemporaryDirectory() as td:
        root = make_repo(Path(td) / "vault")
        captured: dict[str, object] = {}

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            captured["env"] = kwargs["env"]
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with (
            mock.patch.dict(os.environ, poisoned),
            mock.patch.object(checkpoint_module.subprocess, "run", side_effect=fake_run),
        ):
            checkpoint_module._git(root, ["status"])

        cmd = captured["cmd"]
        env = captured["env"]
        assert isinstance(cmd, list) and isinstance(env, dict)
        assert "core.fsmonitor=false" in cmd
        assert f"core.hooksPath={os.devnull}" in cmd
        assert f"core.attributesFile={os.devnull}" in cmd
        assert "diff.external=" in cmd
        assert "core.pager=cat" in cmd
        for key in poisoned:
            assert key not in env, key

        with mock.patch.object(
            checkpoint_module.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(cmd=["git", "status"], timeout=10),
        ):
            expect_code("GIT_FAILED", lambda: checkpoint_module._git(root, ["status"]))
            expect_code(
                "GIT_FAILED",
                lambda: checkpoint_module._resolve_commit_identity(root),
            )


def _marker_command(root: Path, name: str) -> tuple[str, Path]:
    """A harmless command that leaves a file when Git starts it."""

    marker = root.parent / f"{name}-ran"
    return f"sh -c 'touch \"{marker}\"; cat'", marker


def test_git_filters_in_the_vault_config_are_refused_and_not_run() -> None:
    for key, included in (("clean", False), ("process", False), ("clean", True)):
        with tempfile.TemporaryDirectory() as td:
            root = make_repo(Path(td) / "vault")
            command, marker = _marker_command(root, "filter")
            (root / ".git/info/attributes").write_text("*.md filter=note\n")
            if included:
                git(root, "config", "-f", ".git/more", f"filter.note.{key}", command)
                git(root, "config", "include.path", "more")
            else:
                git(root, "config", f"filter.note.{key}", command)
            transaction(root)
            head = git(root, "rev-parse", "HEAD")
            expect_code(
                "GIT_FILTER_CONFIGURED",
                lambda: checkpoint_operation(root, "save-one", run_lint=False),
            )
            assert not marker.exists(), (key, included)
            assert git(root, "rev-parse", "HEAD") == head


def test_drivers_and_signing_programs_of_the_vault_never_start() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = make_repo(Path(td) / "vault")
        command, marker = _marker_command(root, "driver")
        (root / ".git/info/attributes").write_text("*.md diff=note merge=note\n")
        for key in (
            "diff.note.command", "diff.note.textconv", "diff.external", "merge.note.driver",
            "gpg.program", "core.fsmonitor", "core.pager", "core.editor", "core.sshCommand",
        ):
            git(root, "config", key, command)
        git(root, "config", "commit.gpgsign", "true")
        transaction(root)
        result = checkpoint_operation(root, "save-one", run_lint=False)
        assert result["paths"] == ["wiki/Note.md"]
        assert not marker.exists()


def test_a_missing_object_is_an_error_and_not_a_fetch() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = make_repo(Path(td) / "vault")
        other = make_repo(Path(td) / "other")
        (other / "wiki/Else.md").write_text("only in the other repository\n")
        git(other, "add", ".")
        git(other, "commit", "-qm", "more")
        blob = git(other, "rev-parse", "HEAD:wiki/Else.md")
        git(other, "config", "uploadpack.allowFilter", "true")
        git(other, "config", "uploadpack.allowAnySHA1InWant", "true")
        git(root, "config", "core.repositoryFormatVersion", "1")
        git(root, "config", "extensions.partialClone", "origin")
        git(root, "config", "remote.origin.url", str(other))
        git(root, "config", "remote.origin.promisor", "true")
        expect_code(
            "GIT_FAILED",
            lambda: checkpoint_module._git_bytes(root, ["cat-file", "blob", blob]),
        )


PAGE = (
    "---\ntitle: {title}\ntype: concept\nstatus: developing\ncreated: 2026-01-01\n"
    "updated: 2026-01-01\ntags: [test]\n---\n# {title}\n"
)


def save(root: Path, operation_id: str, title: str) -> dict:
    """One save as the skill makes it: a new note plus a rewritten index."""

    index = root / "wiki/index.md"
    before = index.read_text(encoding="utf-8")
    return apply_bundle(
        root,
        {
            "schema": BUNDLE_SCHEMA,
            "operation_id": operation_id,
            "operation_type": "save",
            "expected_hashes": {
                f"wiki/{title}.md": None,
                "wiki/index.md": hashlib.sha256(before.encode()).hexdigest(),
            },
            "writes": [
                {
                    "path": f"wiki/{title}.md",
                    "mode": "create",
                    "content": PAGE.format(title=title),
                },
                {
                    "path": "wiki/index.md",
                    "mode": "replace",
                    "content": before + f"- [[{title}]]\n",
                },
            ],
        },
    )


def refusal(callback) -> CheckpointError:
    try:
        callback()
    except CheckpointError as exc:
        return exc
    raise AssertionError("expected a checkpoint refusal")


def offered_command(message: str) -> list[str]:
    return shlex.split(message[message.index("python3 ") :])


def committed_paths(root: Path) -> list[str]:
    return git(root, "show", "--name-only", "--pretty=format:", "HEAD").split()


def test_two_saves_are_refused_alone_and_committed_together() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = make_repo(Path(td) / "my vault")
        save(root, "s-one", "One")
        save(root, "s-two", "Two")

        first = refusal(lambda: checkpoint_operation(root, "s-one"))
        assert first.code == "TRANSACTION_DRIFT", str(first)
        second = refusal(lambda: checkpoint_operation(root, "s-two"))
        assert second.code == "EARLIER_OPERATIONS_NOT_CHECKPOINTED", str(second)
        assert "s-one" in str(second)
        assert git(root, "rev-list", "--count", "HEAD") == "1"

        command = offered_command(str(first))
        assert command == offered_command(str(second))
        assert command[-2:] == ["s-one", "s-two"]
        run = subprocess.run(
            [sys.executable, *command[1:]],
            cwd=td,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert run.returncode == 0, run.stderr
        result = json.loads(run.stdout)
        assert result["operation_ids"] == ["s-one", "s-two"]
        assert "history_note" not in result
        assert sorted(committed_paths(root)) == [
            "wiki/One.md",
            "wiki/Two.md",
            "wiki/index.md",
        ]
        assert git(root, "rev-list", "--count", "HEAD") == "2"
        assert git(root, "status", "--porcelain", "wiki") == ""

        for operation_id in ("s-one", "s-two"):
            directory = root / ".vault-meta/transactions" / operation_id
            record = json.loads((directory / "checkpoint.json").read_text())
            assert record["operation_id"] == operation_id
            assert record["commit"] == result["commit"]
            assert not (directory / "checkpoint.pending.json").exists()
        # Any order, or one member, names the same finished checkpoint.
        for again in (["s-one", "s-two"], ["s-two", "s-one"], "s-one", ["s-two"]):
            assert checkpoint_operation(root, again) == result
        assert git(root, "rev-list", "--count", "HEAD") == "2"

        save(root, "s-three", "Three")
        mixed = refusal(lambda: checkpoint_operation(root, ["s-two", "s-three"]))
        assert mixed.code == "ALREADY_CHECKPOINTED"
        assert offered_command(str(mixed))[-1:] == ["s-three"]
        alone = checkpoint_operation(root, "s-three")
        assert "operation_ids" not in alone and "history_note" not in alone


def test_group_checkpoint_names_an_unlisted_operation_between() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = make_repo(Path(td) / "vault")
        for operation_id, title in (("a", "A"), ("b", "B"), ("c", "C")):
            save(root, operation_id, title)
        middle = refusal(
            lambda: checkpoint_operation(root, ["a", "c"], run_lint=False)
        )
        assert middle.code == "EARLIER_OPERATIONS_NOT_CHECKPOINTED"
        command = offered_command(str(middle))
        assert command[-4:] == ["--skip-lint", "a", "b", "c"]
        expect_code(
            "INVALID_OPERATION_ID",
            lambda: checkpoint_operation(root, ["a", "a"], run_lint=False),
        )
        expect_code("INVALID_OPERATION_ID", lambda: checkpoint_operation(root, []))
        assert git(root, "rev-list", "--count", "HEAD") == "1"


def test_group_checkpoint_keeps_the_exact_state_guarantees() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = make_repo(Path(td) / "vault")
        save(root, "a", "A")
        save(root, "b", "B")
        git(root, "add", "wiki/A.md")
        expect_code(
            "UNRELATED_STAGED_CHANGES",
            lambda: checkpoint_operation(root, ["a", "b"], run_lint=False),
        )
        git(root, "reset", "-q", "HEAD", "--", "wiki/A.md")

        # A file only the first operation wrote must still match that operation.
        original = (root / "wiki/A.md").read_bytes()
        (root / "wiki/A.md").write_text("edited by hand\n", encoding="utf-8")
        for request in (["a", "b"], "a", "b"):
            stopped = refusal(
                lambda: checkpoint_operation(root, request, run_lint=False)
            )
            assert "wiki/A.md" in str(stopped), str(stopped)
            # A command that cannot succeed is not offered.
            assert "python3 " not in str(stopped), str(stopped)
        (root / "wiki/A.md").write_bytes(original)

        # The receipt of an earlier listed operation must match its own journal.
        receipt = root / ".vault-meta/transactions/a/changed-paths.json"
        saved = receipt.read_text(encoding="utf-8")
        tampered = json.loads(saved)
        tampered["hashes"]["wiki/index.md"] = "0" * 64
        receipt.write_text(json.dumps(tampered), encoding="utf-8")
        expect_code(
            "INVALID_TRANSACTION_RESULT",
            lambda: checkpoint_operation(root, ["a", "b"], run_lint=False),
        )
        receipt.write_text(saved, encoding="utf-8")
        assert git(root, "rev-list", "--count", "HEAD") == "1"
        checkpoint_operation(root, ["a", "b"], run_lint=False)


def test_group_checkpoint_resumes_after_an_interruption_at_every_write() -> None:
    original_write = checkpoint_module._CheckpointStore.write
    interruptions = 0
    for stop_at in range(1, 10):
        with tempfile.TemporaryDirectory() as td:
            root = make_repo(Path(td) / "vault")
            save(root, "a", "A")
            save(root, "b", "B")
            calls = 0

            def interrupted(store, name, value):
                nonlocal calls
                calls += 1
                if calls == stop_at:
                    raise OSError("injected interruption")
                return original_write(store, name, value)

            checkpoint_module._CheckpointStore.write = interrupted
            try:
                checkpoint_operation(
                    root, ["a", "b"], message="mine", as_of="2026-07-11"
                )
            except OSError as exc:
                assert "injected interruption" in str(exc)
            else:
                break
            finally:
                checkpoint_module._CheckpointStore.write = original_write
            interruptions += 1

            if stop_at > 2:
                # Pruning everything it may must not strand the checkpoint.
                prune_transactions(root, keep_last=0, apply=True, approve=lambda names: None)
            if stop_at > 1:
                save(root, "c", "C")
                blocked = refusal(lambda: checkpoint_operation(root, "c"))
                assert blocked.code == "PENDING_CHECKPOINT_EXISTS"
                command = offered_command(str(blocked))
                assert command[-2:] == ["a", "b"]
                run = subprocess.run(
                    [sys.executable, *command[1:]],
                    cwd=td,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                assert run.returncode == 0, run.stderr
                result = json.loads(run.stdout)
                assert result["lint_as_of"] == "2026-07-11"
                assert git(root, "log", "-1", "--format=%s") == "mine"
            else:
                result = checkpoint_operation(root, ["a", "b"])
            assert result["operation_ids"] == ["a", "b"]
            assert git(root, "rev-list", "--count", "HEAD") == "2"
            for operation_id in ("a", "b"):
                directory = root / ".vault-meta/transactions" / operation_id
                assert (directory / "checkpoint.json").is_file()
                assert not (directory / "checkpoint.pending.json").exists()
    assert interruptions == 4, interruptions


def interrupt_by_git_lock(root: Path, *args, **options) -> None:
    """Leave a pending checkpoint behind that never reached the branch."""

    lock = root / ".git" / (git(root, "symbolic-ref", "HEAD") + ".lock")
    lock.write_text("", encoding="utf-8")
    try:
        stopped = refusal(lambda: checkpoint_operation(root, *args, **options))
        assert stopped.code == "CHECKPOINT_REF_CHANGED", str(stopped)
    finally:
        lock.unlink()


def pending_operations(root: Path) -> list[str]:
    found = root.glob(".vault-meta/transactions/*/checkpoint.pending.json")
    return sorted(path.parent.name for path in found)


def commit_other_file(root: Path) -> None:
    (root / "other.txt").write_text("x\n", encoding="utf-8")
    git(root, "add", "other.txt")
    git(root, "commit", "-qm", "other work")


def test_interrupted_checkpoint_is_rebuilt_after_another_commit() -> None:
    for request in ("a", "b", ["a", "b"]):
        with tempfile.TemporaryDirectory() as td:
            root = make_repo(Path(td) / "vault")
            save(root, "a", "A")
            interrupt_by_git_lock(root, "a", message="mine", as_of="2026-07-11")
            assert pending_operations(root) == ["a"]
            commit_other_file(root)
            other = git(root, "rev-parse", "HEAD")
            if request == "a":
                result = checkpoint_operation(root, "a")
                assert git(root, "log", "-1", "--format=%s") == "mine"
                # The lint of a new commit is not pinned to the older attempt.
                assert result["lint_as_of"] != "2026-07-11"
            else:
                save(root, "b", "B")
                if request == "b":
                    stopped = refusal(lambda: checkpoint_operation(root, "b"))
                    assert offered_command(str(stopped))[-2:] == ["a", "b"]
                result = checkpoint_operation(root, ["a", "b"])
            assert result["parent"] == other
            assert git(root, "rev-parse", "HEAD") == result["commit"]
            assert git(root, "rev-list", "--count", "HEAD") == "3"
            assert "other.txt" not in committed_paths(root)
            assert git(root, "status", "--porcelain", "wiki") == ""
            assert pending_operations(root) == []


def test_interrupted_checkpoint_is_rebuilt_when_git_removed_its_commit() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = make_repo(Path(td) / "vault")
        save(root, "a", "A")
        interrupt_by_git_lock(root, "a", run_lint=False)
        git(root, "prune", "--expire=now")
        checkpoint_operation(root, "a", run_lint=False)
        assert git(root, "rev-list", "--count", "HEAD") == "2"


def test_rebuilt_checkpoint_keeps_the_normal_checks() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = make_repo(Path(td) / "vault")
        save(root, "a", "A")
        interrupt_by_git_lock(root, "a", run_lint=False)
        edit(root / "wiki/A.md", "committed by the user")
        git(root, "add", "wiki/A.md")
        git(root, "commit", "-qm", "my edit")
        head = git(root, "rev-parse", "HEAD")
        expect_code(
            "TRANSACTION_DRIFT", lambda: checkpoint_operation(root, "a", run_lint=False)
        )
        git(root, "add", "wiki")
        git(root, "commit", "-qm", "the rest")
        assert git(root, "rev-parse", "HEAD~1") == head
        # What the user committed by hand no longer blocks the next save.
        save(root, "b", "B")
        result = checkpoint_operation(root, "b", run_lint=False)
        assert sorted(result["paths"]) == ["wiki/B.md", "wiki/index.md"]
        assert pending_operations(root) == []


def test_published_checkpoint_is_finished_and_never_committed_twice() -> None:
    original_write = checkpoint_module._CheckpointStore.write
    with tempfile.TemporaryDirectory() as td:
        root = make_repo(Path(td) / "vault")
        save(root, "a", "A")

        def fail_final(store, name, value):
            if name == checkpoint_module.FINAL_NAME:
                raise OSError("injected interruption")
            return original_write(store, name, value)

        checkpoint_module._CheckpointStore.write = fail_final
        try:
            checkpoint_operation(root, "a", run_lint=False)
        except OSError:
            pass
        else:
            raise AssertionError("expected an interruption")
        finally:
            checkpoint_module._CheckpointStore.write = original_write
        published = git(root, "rev-parse", "HEAD")
        commit_other_file(root)
        save(root, "b", "B")
        stopped = refusal(lambda: checkpoint_operation(root, "b", run_lint=False))
        assert stopped.code == "PENDING_CHECKPOINT_EXISTS"
        assert pending_operations(root) == ["a"]
        result = checkpoint_operation(root, "a", run_lint=False)
        assert result["commit"] == published
        assert git(root, "rev-list", "--count", "HEAD") == "3"
        checkpoint_operation(root, "b", run_lint=False)
        assert git(root, "rev-list", "--count", "HEAD") == "4"


def test_unpublished_checkpoint_is_kept_while_its_branch_waits() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = make_repo(Path(td) / "vault")
        branch = git(root, "symbolic-ref", "--short", "HEAD")
        save(root, "a", "A")
        interrupt_by_git_lock(root, "a", message="mine", run_lint=False)
        git(root, "checkout", "-q", "-b", "side")
        commit_other_file(root)
        expect_code(
            "CHECKPOINT_REF_CHANGED",
            lambda: checkpoint_operation(root, "a", run_lint=False),
        )
        git(root, "checkout", "-q", branch)
        checkpoint_operation(root, "a", run_lint=False)
        assert git(root, "log", "-1", "--format=%s") == "mine"
        assert git(root, "rev-list", "--count", "HEAD") == "2"


def test_rebuild_survives_an_interruption_at_every_step() -> None:
    """Stop the rebuild of a group before each record write or removal."""

    store_class = checkpoint_module._CheckpointStore
    originals = {name: getattr(store_class, name) for name in ("write", "unlink")}
    steps = 0
    for request in (["a", "b"], ["a", "b", "c"]):
        for stop_at in range(1, 30):
            with tempfile.TemporaryDirectory() as td:
                root = make_repo(Path(td) / "vault")
                save(root, "a", "A")
                save(root, "b", "B")
                interrupt_by_git_lock(root, ["a", "b"], message="mine", run_lint=False)
                assert pending_operations(root) == ["a", "b"]
                commit_other_file(root)
                if "c" in request:
                    save(root, "c", "C")
                calls = 0

                def stopping(name):
                    def call(store, *args):
                        nonlocal calls
                        calls += 1
                        if calls == stop_at:
                            raise OSError("injected interruption")
                        return originals[name](store, *args)

                    return call

                for name in originals:
                    setattr(store_class, name, stopping(name))
                try:
                    checkpoint_operation(root, request, run_lint=False)
                except OSError as exc:
                    assert "injected interruption" in str(exc)
                else:
                    break
                finally:
                    for name, method in originals.items():
                        setattr(store_class, name, method)
                steps += 1
                result = checkpoint_operation(root, request, run_lint=False)
                assert result["operation_ids"] == request
                assert git(root, "rev-list", "--count", "HEAD") == "3"
                if "c" not in request:
                    assert git(root, "log", "-1", "--format=%s") == "mine"
                assert pending_operations(root) == []
                assert git(root, "status", "--porcelain", "wiki") == ""
    # Six per group of two; the group of three also drops two old records.
    assert steps == 6 + 11, steps


def test_history_committed_by_hand_needs_no_group() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = make_repo(Path(td) / "vault")
        save(root, "a", "A")
        git(root, "add", "wiki")
        git(root, "commit", "-qm", "by hand")
        save(root, "b", "B")
        result = checkpoint_operation(root, "b", run_lint=False)
        assert sorted(result["paths"]) == ["wiki/B.md", "wiki/index.md"]
        assert "history_note" not in result


def edit(path: Path, line: str) -> None:
    path.write_text(path.read_text(encoding="utf-8") + line + "\n", encoding="utf-8")


def test_history_committed_by_hand_and_edited_since_needs_no_group() -> None:
    # Edited before the commit, after it, or both; one commit or one per file.
    for early in (False, True):
        for late in (False, True):
            for commits in (["wiki"], ["wiki/A.md", "wiki/index.md"]):
                with tempfile.TemporaryDirectory() as td:
                    root = make_repo(Path(td) / "vault")
                    save(root, "a", "A")
                    if early:
                        edit(root / "wiki/A.md", "edit one")
                        edit(root / "wiki/index.md", "index edit one")
                    for path in commits:
                        git(root, "add", path)
                        git(root, "commit", "-qm", "by hand")
                    if late:
                        edit(root / "wiki/A.md", "edit two")
                        edit(root / "wiki/index.md", "index edit two")
                    committed = git(root, "rev-parse", "HEAD:wiki/A.md")
                    live = (root / "wiki/A.md").read_bytes()
                    save(root, "b", "B")
                    checkpoint_operation(root, "b", run_lint=False)
                    assert sorted(committed_paths(root)) == [
                        "wiki/B.md",
                        "wiki/index.md",
                    ]
                    # The edit of the older note stays where it was: uncommitted.
                    assert git(root, "rev-parse", "HEAD:wiki/A.md") == committed
                    assert (root / "wiki/A.md").read_bytes() == live


def test_note_that_no_commit_holds_still_blocks_a_later_save() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = make_repo(Path(td) / "vault")
        save(root, "a", "A")
        git(root, "add", "wiki/index.md")
        git(root, "commit", "-qm", "only the index")
        save(root, "b", "B")
        stopped = refusal(lambda: checkpoint_operation(root, "b", run_lint=False))
        assert stopped.code == "EARLIER_OPERATIONS_NOT_CHECKPOINTED"
        assert "result in wiki/A.md. " in str(stopped), str(stopped)
        assert offered_command(str(stopped))[-2:] == ["a", "b"]
        edit(root / "wiki/A.md", "edited, and in no commit")
        stopped = refusal(lambda: checkpoint_operation(root, "b", run_lint=False))
        assert "wiki/A.md changed afterwards" in str(stopped), str(stopped)
        assert git(root, "rev-list", "--count", "HEAD") == "2"


def test_older_version_in_git_does_not_count_as_the_result() -> None:
    for redated in (False, True):
        with tempfile.TemporaryDirectory() as td:
            root = make_repo(Path(td) / "vault")
            note = root / "wiki/A.md"
            note.write_text(PAGE.format(title="A"), encoding="utf-8")
            git(root, "add", "wiki/A.md")
            git(root, "commit", "-qm", "old", "--date=2026-01-01T00:00:00Z")
            edit(note, "not in Git, and replaced by the operation")
            index = root / "wiki/index.md"
            before = {path: path.read_bytes() for path in (note, index)}
            apply_bundle(
                root,
                {
                    "schema": BUNDLE_SCHEMA,
                    "operation_id": "a",
                    "operation_type": "save",
                    "expected_hashes": {
                        str(path.relative_to(root)): hashlib.sha256(raw).hexdigest()
                        for path, raw in before.items()
                    },
                    "writes": [
                        {
                            "path": str(path.relative_to(root)),
                            "mode": "replace",
                            "content": raw.decode() + "- from a\n",
                        }
                        for path, raw in before.items()
                    ],
                },
            )
            if redated:
                # A new committer date on old content proves nothing.
                git(root, "commit", "-q", "--amend", "-m", "reworded")
            else:
                # Neither does a commit of what was staged before the operation.
                blob = subprocess.run(
                    ["git", "hash-object", "-w", "--stdin"],
                    cwd=root,
                    input=before[note],
                    capture_output=True,
                    check=True,
                ).stdout.decode()
                git(
                    root,
                    "update-index",
                    "--cacheinfo",
                    f"100644,{blob.strip()},wiki/A.md",
                )
                git(root, "commit", "-qm", "staged earlier")
            edit(note, "edited since")
            save(root, "b", "B")
            stopped = refusal(lambda: checkpoint_operation(root, "b", run_lint=False))
            assert stopped.code == "EARLIER_OPERATIONS_NOT_CHECKPOINTED"
            assert "result in wiki/A.md" in str(stopped), str(stopped)


def test_pruned_history_is_reported_and_does_not_block() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = make_repo(Path(td) / "vault")
        save(root, "a", "A")
        save(root, "b", "B")
        prune_transactions(root, keep_last=1, apply=True, approve=lambda names: None)
        assert not (root / ".vault-meta/transactions/a").exists()
        result = checkpoint_operation(root, "b", run_lint=False)
        assert "wiki/index.md" in result["history_note"]
        assert checkpoint_operation(root, "b", run_lint=False) == result


def test_missing_journal_is_reported_for_one_operation_and_refused_for_more() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = make_repo(Path(td) / "vault")
        save(root, "a", "A")
        save(root, "b", "B")
        (root / ".vault-meta/transactions/b/journal.json").unlink()
        expect_code(
            "INVALID_TRANSACTION_RESULT",
            lambda: checkpoint_operation(root, ["a", "b"], run_lint=False),
        )
        result = checkpoint_operation(root, "b", run_lint=False)
        assert "no readable journal" in result["history_note"]


def test_operation_skipped_by_an_older_checkpoint_can_still_be_committed() -> None:
    """Earlier releases committed the last save alone; the first stays untracked."""

    with tempfile.TemporaryDirectory() as td:
        root = make_repo(Path(td) / "vault")
        save(root, "a", "A")
        save(root, "b", "B")
        guard = checkpoint_module._require_complete_group
        checkpoint_module._require_complete_group = lambda *_a, **_k: None
        try:
            checkpoint_operation(root, "b", run_lint=False)
        finally:
            checkpoint_module._require_complete_group = guard
        stopped = refusal(lambda: checkpoint_operation(root, "a", run_lint=False))
        assert stopped.code == "TRANSACTION_DRIFT"
        assert "already checkpointed" in str(stopped) and "b" in str(stopped)

        save(root, "c", "C")
        stopped = refusal(lambda: checkpoint_operation(root, "c", run_lint=False))
        assert offered_command(str(stopped))[-2:] == ["a", "c"]
        result = checkpoint_operation(root, ["a", "c"], run_lint=False)
        assert "history_note" not in result, result
        assert sorted(committed_paths(root)) == [
            "wiki/A.md",
            "wiki/C.md",
            "wiki/index.md",
        ]


def test_operations_that_share_only_ignored_paths_stay_independent() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = make_repo(Path(td) / "vault")
        (root / ".gitignore").write_text(".vault-meta/\n.obsidian/\n", encoding="utf-8")
        git(root, "add", ".gitignore")
        git(root, "commit", "-qm", "ignore runtime state")
        previous: str | None = None
        for operation_id, page in (("a", "wiki/hot.md"), ("b", "wiki/overview.md")):
            settings = json.dumps({"operation": operation_id}) + "\n"
            apply_bundle(
                root,
                {
                    "schema": BUNDLE_SCHEMA,
                    "operation_id": operation_id,
                    "operation_type": "setup",
                    "expected_hashes": {".obsidian/app.json": previous, page: None},
                    "writes": [
                        {
                            "path": ".obsidian/app.json",
                            "mode": "create" if previous is None else "replace",
                            "content": settings,
                        },
                        {
                            "path": page,
                            "mode": "create",
                            "content": "---\ntype: meta\n---\n# Page\n",
                        },
                    ],
                },
            )
            previous = hashlib.sha256(settings.encode()).hexdigest()
        result = checkpoint_operation(root, "b", run_lint=False)
        assert result["paths"] == ["wiki/overview.md"]


def main() -> None:
    test_checkpoint_commits_exact_operation()
    test_checkpoint_respects_gitignore_and_reports_skipped_metadata()
    test_existing_checkpoint_is_not_success_after_branch_reset()
    test_checkpoint_ignores_external_git_object_store_overrides()
    test_unrelated_staging_and_drift_are_rejected()
    test_intent_to_add_index_state_is_rejected_and_preserved()
    test_executable_mode_drift_is_rejected_before_ref_update()
    test_executable_mode_drift_is_ignored_when_core_filemode_is_false()
    test_invalid_core_filemode_fails_closed()
    test_core_filemode_false_still_rejects_content_mismatch()
    test_operation_ids_and_transaction_directories_are_confined()
    test_temporary_index_freezes_verified_bytes()
    test_retry_finalizes_one_commit_after_final_record_failure()
    test_binary_raw_checkpoint_uses_blob_bytes()
    test_provenance_lint_is_checkpoint_blocking()
    test_checkpoint_records_pinned_provenance_date()
    test_checkpoint_rejects_datetime_as_a_date()
    test_nested_vault_cannot_checkpoint_parent_repository()
    test_checkpoint_state_message_and_runtime_bounds_fail_closed()
    test_checkpoint_uses_global_git_identity_and_fails_cleanly_when_missing()
    test_other_pending_validates_final_checkpoint_before_unlinking_pending()
    test_checkpoint_git_env_cli_hardening_and_timeout_mapping()
    test_git_filters_in_the_vault_config_are_refused_and_not_run()
    test_drivers_and_signing_programs_of_the_vault_never_start()
    test_a_missing_object_is_an_error_and_not_a_fetch()
    test_two_saves_are_refused_alone_and_committed_together()
    test_group_checkpoint_names_an_unlisted_operation_between()
    test_group_checkpoint_keeps_the_exact_state_guarantees()
    test_group_checkpoint_resumes_after_an_interruption_at_every_write()
    test_interrupted_checkpoint_is_rebuilt_after_another_commit()
    test_interrupted_checkpoint_is_rebuilt_when_git_removed_its_commit()
    test_rebuilt_checkpoint_keeps_the_normal_checks()
    test_published_checkpoint_is_finished_and_never_committed_twice()
    test_unpublished_checkpoint_is_kept_while_its_branch_waits()
    test_rebuild_survives_an_interruption_at_every_step()
    test_history_committed_by_hand_needs_no_group()
    test_history_committed_by_hand_and_edited_since_needs_no_group()
    test_note_that_no_commit_holds_still_blocks_a_later_save()
    test_older_version_in_git_does_not_count_as_the_result()
    test_pruned_history_is_reported_and_does_not_block()
    test_missing_journal_is_reported_for_one_operation_and_refused_for_more()
    test_operation_skipped_by_an_older_checkpoint_can_still_be_committed()
    test_operations_that_share_only_ignored_paths_stay_independent()
    print("All checkpoint tests passed.")


if __name__ == "__main__":
    main()
