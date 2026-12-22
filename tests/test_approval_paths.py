#!/usr/bin/env python3
"""Every deleting or lock-breaking core command needs a person's approval.

The tests use the real gate file with its state folder moved to a temporary
home, and give the approval themselves the way the hook or the person would.
"""

from __future__ import annotations

import importlib.util
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GATE = ROOT / "scripts" / "approval_gate.py"
QUEUE = ".vault-meta/capture/queue.json"

# Runs the real CLI. Only the gate's state folder is moved.
WRAPPER = """
import importlib.util, pathlib, sys
sys.dont_write_bytecode = True
sys.path.insert(0, {root!r})
spec = importlib.util.spec_from_file_location("approval_gate", {gate!r})
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)
gate._home = lambda: pathlib.Path({home!r})
sys.modules["approval_gate"] = gate
from claude_obsidian.cli import main
raise SystemExit(main())
"""


def _snapshot(root: Path) -> dict[str, bytes | None]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes() if path.is_file() else None
        for path in sorted(root.rglob("*"))
    }


class ApprovalPathTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.home = self.base / "home"
        self.home.mkdir()
        self.vault = self.base / "My Vault"
        for name in (".obsidian", "wiki", ".raw", ".vault-meta/transactions"):
            (self.vault / name).mkdir(parents=True)
        self.wrapper = self.base / "wrapper.py"
        self.wrapper.write_text(
            WRAPPER.format(root=str(ROOT), gate=str(GATE), home=str(self.home)),
            encoding="utf-8",
        )
        spec = importlib.util.spec_from_file_location("approval_gate_under_test", GATE)
        assert spec is not None and spec.loader is not None
        self.gate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.gate)
        self.gate._home = lambda: self.home

    # Subjects ------------------------------------------------------------

    def add_operation(self, name: str, *, state: str = "complete", epoch: float = 1.0) -> None:
        operation = self.vault / ".vault-meta/transactions" / name
        operation.mkdir()
        (operation / "journal.json").write_text(
            json.dumps({"state": state, "completed_epoch": epoch}), encoding="utf-8"
        )
        (operation / "changed-paths.json").write_text("{}", encoding="utf-8")

    def seed_operations(self) -> None:
        for index in range(3):
            self.add_operation(f"op-{index}", epoch=float(index + 1))

    def seed_queue(self) -> None:
        for index in range(2):
            entry = json.loads(
                self.run_core("capture", "queue", "enqueue", "filesystem", f"inbox/{index}.txt").stdout
            )
            claimed = json.loads(self.run_core("capture", "queue", "claim", entry["id"]).stdout)
            token = claimed["claim"]["token"] if "claim" in claimed else claimed["claim_token"]
            done = self.run_core("capture", "queue", "complete", entry["id"], token, "{}")
            self.assertEqual(0, done.returncode, done.stderr)

    def seed_lock(self, relative: str) -> Path:
        """A lock whose owner is dead, so force removes it at once."""

        lock = self.vault / relative
        lock.mkdir(parents=True)
        dead = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True, text=True)
        (lock / "owner.json").write_text(
            json.dumps(
                {
                    "pid": int(dead.stdout),
                    "host": socket.gethostname(),
                    "started_epoch": time.time(),
                    "token": "abandoned",
                }
            ),
            encoding="utf-8",
        )
        return lock

    # Running -------------------------------------------------------------

    def run_core(self, *arguments: str, ticket: str | None = None) -> subprocess.CompletedProcess[str]:
        environment = {
            key: value
            for key, value in os.environ.items()
            if key not in {"APPROVAL_TICKET", "CLAUDE_OBSIDIAN_VAULT"}
        }
        if ticket is not None:
            environment["APPROVAL_TICKET"] = ticket
        return subprocess.run(
            [sys.executable, str(self.wrapper), *arguments, "--vault", str(self.vault)],
            cwd=self.base, env=environment, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=60,
        )

    def plan(self, *command: str) -> dict:
        before = _snapshot(self.vault)
        run = self.run_core(*command)
        self.assertEqual(3, run.returncode, run.stdout + run.stderr)
        plan = json.loads(run.stdout)
        self.assertEqual("approval_required", plan["status"])
        self.assertEqual(before, _snapshot(self.vault), "asking must change nothing")
        return plan

    def assert_needs_person(self, command: tuple[str, ...]) -> dict:
        """Refusals first, then one approved run, then no second run."""

        plan = self.plan(*command)
        approved = (*command, "--plan", plan["plan_id"])
        before = _snapshot(self.vault)
        other = self.plan(*command)["plan_id"]
        for ticket in (None, "", "yes", "9999999999.00.00", self.gate._issue(other)):
            run = self.run_core(*approved, ticket=ticket)
            self.assertEqual(3, run.returncode, run.stdout + run.stderr)
            self.assertEqual("refused", json.loads(run.stdout)["status"])
            self.assertEqual(before, _snapshot(self.vault), "a refusal must change nothing")
        ticket = self.gate._issue(plan["plan_id"])
        run = self.run_core(*approved, ticket=ticket)
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        again = self.run_core(*approved, ticket=ticket)
        self.assertNotEqual(before, _snapshot(self.vault))
        return {"plan": plan, "result": json.loads(run.stdout), "again": again}

    # Commands ------------------------------------------------------------

    def test_transaction_prune(self) -> None:
        self.seed_operations()
        outcome = self.assert_needs_person(("transaction", "prune", "--keep-last", "1", "--apply"))
        self.assertIn("permanently delete 2 finished transaction records", outcome["plan"]["summary"])
        # The count comes before the names: a long line is cut at its end.
        self.assertIn("deletes 2, oldest first: op-0, op-1", outcome["plan"]["summary"])
        self.assertIn("not in Git yet", outcome["plan"]["summary"])
        self.assertIn("op-0, op-1", outcome["plan"]["summary"])
        self.assertIn(str(self.vault), outcome["plan"]["summary"])
        self.assertEqual(2, outcome["result"]["pruned_count"])
        left = [path.name for path in (self.vault / ".vault-meta/transactions").iterdir()]
        self.assertEqual(["op-2"], left)

    def test_capture_queue_prune(self) -> None:
        self.seed_queue()
        outcome = self.assert_needs_person(("capture", "queue", "prune", "--keep-last", "0", "--apply"))
        self.assertEqual(2, outcome["result"]["pruned_count"])
        self.assertEqual([], json.loads((self.vault / QUEUE).read_text(encoding="utf-8"))["entries"])

    def test_forced_transaction_lock(self) -> None:
        lock = self.seed_lock(".vault-meta/mutation.lock")
        outcome = self.assert_needs_person(("transaction", "recover", "--timeout", "0", "--force-stale-lock"))
        self.assertIn("remove a write lock by force", outcome["plan"]["summary"])
        self.assertTrue(outcome["result"]["forced_stale_lock"])
        self.assertFalse(lock.exists())

    def test_forced_queue_lock(self) -> None:
        self.seed_queue()
        lock = self.seed_lock(".vault-meta/capture/queue.lock")
        self.assert_needs_person(("capture", "queue", "recover", "--timeout", "0", "--force-stale-lock"))
        self.assertFalse(lock.exists())

    def test_approval_covers_only_the_records_that_were_shown(self) -> None:
        self.seed_operations()
        command = ("transaction", "prune", "--keep-last", "1", "--apply")
        plan_id = self.plan(*command)["plan_id"]
        self.add_operation("op-3", epoch=9.0)
        before = _snapshot(self.vault)
        for changed in (command, ("transaction", "prune", "--keep-last", "0", "--apply")):
            run = self.run_core(*changed, "--plan", plan_id, ticket=self.gate._issue(plan_id))
            self.assertEqual(4, run.returncode, run.stdout + run.stderr)
            self.assertIn("differs from the approved plan", run.stdout)
            self.assertEqual(before, _snapshot(self.vault))

    def test_approval_covers_only_the_lock_owner_that_was_shown(self) -> None:
        lock = self.seed_lock(".vault-meta/mutation.lock")
        command = ("transaction", "recover", "--timeout", "0", "--force-stale-lock")
        plan_id = self.plan(*command)["plan_id"]
        owner = json.loads((lock / "owner.json").read_text(encoding="utf-8"))
        (lock / "owner.json").write_text(json.dumps({**owner, "token": "someone new"}), encoding="utf-8")
        run = self.run_core(*command, "--plan", plan_id, ticket=self.gate._issue(plan_id))
        self.assertEqual(4, run.returncode, run.stdout + run.stderr)
        self.assertTrue(lock.is_dir())

    def test_run_command_of_the_gate_finishes_an_approved_plan(self) -> None:
        self.seed_operations()
        plan_id = self.plan("transaction", "prune", "--keep-last", "0", "--apply")["plan_id"]
        # What `approve` leaves behind after a person typed the vault name.
        self.assertTrue(self.gate._create(self.gate._folder("tickets") / plan_id, self.gate._issue(plan_id).encode()))
        self.assertEqual(0, self.gate.cmd_run(plan_id))
        self.assertEqual([], list((self.vault / ".vault-meta/transactions").iterdir()))
        with self.assertRaises(self.gate.GateError):
            self.gate.cmd_run(plan_id)

    def test_nothing_to_do_asks_nobody(self) -> None:
        for command in (
            ("transaction", "prune", "--apply"),
            ("capture", "queue", "prune", "--apply"),
            ("transaction", "recover", "--force-stale-lock"),
            ("capture", "queue", "recover", "--force-stale-lock"),
        ):
            with self.subTest(command=command):
                run = self.run_core(*command)
                self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        self.assertFalse((self.home / ".local").exists(), "no plan may be written")

    def test_preview_names_what_would_go(self) -> None:
        self.seed_operations()
        preview = json.loads(self.run_core("transaction", "prune", "--keep-last", "1").stdout)
        self.assertEqual("dry-run", preview["status"])
        self.assertEqual(["op-0", "op-1"], preview["prunable_operations"])
        self.assertIn("a person has to approve", preview["next"])


if __name__ == "__main__":
    unittest.main()
