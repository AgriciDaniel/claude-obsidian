#!/usr/bin/env python3
"""Regression tests for v3.1.0 core hardening fixes."""

from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from claude_obsidian import capture, locks
from claude_obsidian.capture import CaptureQueue, CaptureValidationError
from claude_obsidian.transaction import prune_transactions


class CoreHardeningRegressionTests(unittest.TestCase):
    def test_sniff_metadata_rejects_symlink_even_without_o_nofollow(self) -> None:
        """Native Windows lacks O_NOFOLLOW; sniff_metadata must still reject symlinks."""
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "real.txt"
            target.write_text("hello", encoding="utf-8")
            link = Path(tmp) / "link.txt"
            link.symlink_to(target)
            with patch.object(capture, "read_open_flags", return_value=os.O_RDONLY):
                with self.assertRaises(CaptureValidationError) as ctx:
                    capture.sniff_metadata(link, digest="0" * 64)
                self.assertEqual(ctx.exception.code, "SOURCE_SYMLINK")

    def test_may_reap_lock_owner_ignores_bool_pid_start_ticks(self) -> None:
        """Boolean pid_start_ticks must not be treated as a recycled PID tick count."""
        with tempfile.TemporaryDirectory() as tmp:
            fd = os.open(tmp, os.O_RDONLY | os.O_DIRECTORY)
            try:
                for bad_ticks in (True, False):
                    owner = {
                        "pid": os.getpid(),
                        "host": socket.gethostname(),
                        "started_epoch": 0.0,
                        "pid_start_ticks": bad_ticks,
                    }
                    reap = locks.may_reap_lock_owner(
                        owner,
                        now=10000.0,
                        lock_fd=fd,
                        stale_after=3600.0,
                        force_stale_lock=False,
                    )
                    self.assertFalse(
                        reap,
                        f"live self PID must not be reaped when pid_start_ticks={bad_ticks!r}",
                    )
            finally:
                os.close(fd)

    def test_capture_queue_prune_schema_matches_with_and_without_apply(self) -> None:
        """CaptureQueue.prune returns identical key sets for dry-run, noop, and pruned."""
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            (vault / ".obsidian").mkdir(parents=True)
            queue = CaptureQueue(vault)

            dry_noop = queue.prune(keep_last=0, apply=False)
            applied_noop = queue.prune(keep_last=0, apply=True, approve=lambda names: None)
            self.assertEqual(set(dry_noop.keys()), set(applied_noop.keys()))
            self.assertEqual(applied_noop["prunable_count"], 0)

            for idx in range(2):
                item = queue.enqueue(
                    "filesystem",
                    f"inbox/note-{idx}.md",
                    source_sha256=f"{idx:064x}",
                )
                claimed = queue.claim(worker="test-worker")
                self.assertIsNotNone(claimed)
                assert claimed is not None
                queue.complete(
                    item["id"],
                    claimed["claim"]["token"],
                    {"stored_path": f".raw/captured/note-{idx}.md"},
                )

            dry_prune = queue.prune(keep_last=0, apply=False)
            applied_prune = queue.prune(keep_last=0, apply=True, approve=lambda names: None)
            self.assertEqual(set(dry_prune.keys()), set(applied_prune.keys()))
            self.assertEqual(dry_prune["prunable_count"], 2)
            self.assertEqual(applied_prune["prunable_count"], 2)
            self.assertEqual(applied_prune["pruned_count"], 2)

    def test_prune_transactions_dry_run_respects_dangling_pending_symlink(self) -> None:
        """Dry-run prune must treat a dangling checkpoint.pending.json symlink as pending."""
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            op_dir = vault / ".vault-meta" / "transactions" / "op-001"
            op_dir.mkdir(parents=True)
            (op_dir / "journal.json").write_text(
                json.dumps({"state": "complete", "completed_epoch": 1.0}),
                encoding="utf-8",
            )
            (op_dir / "changed-paths.json").write_text("{}", encoding="utf-8")
            (op_dir / "checkpoint.pending.json").symlink_to("/nonexistent-target")

            dry_run = prune_transactions(vault, keep_last=0, apply=False)
            applied = prune_transactions(vault, keep_last=0, apply=True, approve=lambda names: None)
            self.assertEqual(dry_run["prunable_count"], 0)
            self.assertEqual(dry_run["retained_count"], 1)
            self.assertEqual(applied["prunable_count"], 0)
            self.assertEqual(applied["pruned_count"], 0)
            self.assertEqual(applied["retained_count"], 1)


if __name__ == "__main__":
    unittest.main()
