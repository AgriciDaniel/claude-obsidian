#!/usr/bin/env python3
"""Hermetic tests for the vault-scoped retrieval bootstrap."""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/setup-retrieve.sh"


class SetupRetrieveTests(unittest.TestCase):
    def make_vault(self, parent: Path) -> Path:
        vault = parent / "vault with ünicode"
        page = vault / "wiki/concepts/example.md"
        page.parent.mkdir(parents=True)
        (vault / ".raw").mkdir()
        page.write_text(
            "---\ntype: concept\ntitle: Example\ncreated: 2026-07-11\nupdated: 2026-07-11\naddress: c-000001\n---\n\n# Example\n\nLocal retrieval content.\n",
            encoding="utf-8",
        )
        return vault

    def invoke(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(SCRIPT), *arguments],
            cwd=ROOT,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=20,
        )

    def test_default_preview_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            vault = self.make_vault(Path(directory))
            result = self.invoke("--vault", str(vault), "--no-llm")
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertIn("Dry run only", result.stdout)
            self.assertFalse((vault / ".vault-meta").exists())

    def test_offline_apply_builds_only_selected_vault(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            vault = self.make_vault(Path(directory))
            result = self.invoke("--vault", str(vault), "--no-llm", "--apply")
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertTrue((vault / ".vault-meta/bm25/index.json").is_file())
            self.assertFalse((ROOT / ".vault-meta/bm25/index.json").exists())

    def test_product_root_is_rejected_even_when_explicit(self) -> None:
        metadata_existed = (ROOT / ".vault-meta").exists()
        result = self.invoke("--vault", str(ROOT), "--no-llm")
        self.assertEqual(2, result.returncode)
        self.assertRegex(
            result.stderr,
            r"(PLUGIN_ROOT_IS_NOT_VAULT|VAULT_SENTINEL_MISSING)",
        )
        self.assertEqual(metadata_existed, (ROOT / ".vault-meta").exists())

    def test_check_reports_non_cp1252_vault_path_on_a_legacy_console(self) -> None:
        # The vault path printed by the launcher's Python step crashed on
        # cp1252 before the launcher forced UTF-8 for its Python children.
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory) / "Ω"
            parent.mkdir()
            vault = self.make_vault(parent)
            env = os.environ.copy()
            env["PYTHONIOENCODING"] = "cp1252"
            result = subprocess.run(
                ["bash", str(SCRIPT), "--vault", str(vault), "--check"],
                cwd=ROOT,
                env=env,
                capture_output=True,
                check=False,
                timeout=20,
            )
            self.assertEqual(
                0, result.returncode, result.stderr.decode("utf-8", "replace")
            )
            stdout = result.stdout.decode("utf-8")
            self.assertIn(f"Vault: {vault.resolve()}", stdout)
            self.assertIn("not built yet", stdout)

    @unittest.skipIf(os.name == "nt", "Windows paths are not bytes")
    def test_a_path_that_is_not_utf8_is_a_clean_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            vault = self.make_vault(Path(directory))
            missing = os.fsencode(vault) + b"-\xff"
            real = os.fsencode(directory) + b"/real-\xff"
            try:
                os.makedirs(real + b"/wiki")
                os.makedirs(real + b"/.obsidian")
            except OSError:  # APFS takes valid UTF-8 names only
                real = missing
            core = [sys.executable, str(ROOT / "scripts/claude-obsidian.py")]
            commands = [
                [*start, "--vault", path]
                for path in (missing, real)
                for start in (
                    ["bash", str(SCRIPT)],
                    ["bash", str(ROOT / "scripts/detect-transport.sh"), "--peek"],
                    [*core, "doctor"],
                )
            ]
            commands.append(
                ["bash", str(ROOT / "scripts/wiki-lock.sh"), "acquire", b"wiki/\xff.md"]
            )
            for command in commands:
                with self.subTest(command=command):
                    result = subprocess.run(
                        command, cwd=vault, capture_output=True, check=False, timeout=20,
                        env={**os.environ, "WIKI_LOCK_VAULT": str(vault)},
                    )
                    stderr = result.stderr.decode("utf-8")
                    self.assertEqual(2, result.returncode, stderr)
                    self.assertTrue(stderr.startswith("ERR"), stderr)
                    self.assertNotIn("Traceback", stderr)

    def test_apply_with_paid_or_remote_prefixes_only_prints_the_steps(self) -> None:
        for flag, needed in (
            ("--allow-egress", "--all --allow-egress --rebuild"),
            ("--allow-remote-ollama", "--ollama-url URL --allow-remote-ollama --rebuild"),
        ):
            with self.subTest(flag=flag), tempfile.TemporaryDirectory() as directory:
                vault = self.make_vault(Path(directory))
                result = self.invoke("--vault", str(vault), "--apply", "--rebuild", flag)
                self.assertEqual(2, result.returncode, result.stderr)
                self.assertFalse((vault / ".vault-meta").exists())
                self.assertIn("needs a person's approval", result.stderr)
                steps = [line for line in result.stderr.splitlines() if "python3 " in line]
                self.assertEqual(2, len(steps))
                self.assertIn(needed, steps[0])
                # The printed commands must work for a path with spaces.
                first, last = (shlex.split(step)[1:] for step in steps)
                self.assertEqual(
                    ["python3", "-I", str(ROOT / "scripts/contextual-prefix.py"), "--vault",
                     str(vault.resolve()), "--all"], first[:6])
                self.assertEqual(
                    ["python3", str(ROOT / "scripts/bm25-index.py"), "--vault",
                     str(vault.resolve()), "build"], last)
                self.assertLess(result.stderr.index("contextual-prefix.py"),
                                result.stderr.index("approval_gate.py run"))
                self.assertLess(result.stderr.index("approval_gate.py run"),
                                result.stderr.index("bm25-index.py"))

    def test_preview_with_paid_prefixes_does_not_suggest_apply(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            vault = self.make_vault(Path(directory))
            result = self.invoke("--vault", str(vault), "--allow-egress")
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertIn("Dry run only.", result.stdout)
            self.assertIn("approval_gate.py run", result.stdout)
            self.assertNotIn("Repeat with --apply", result.stdout)
            self.assertFalse((vault / ".vault-meta").exists())

    def test_egress_flags_are_mutually_exclusive(self) -> None:
        result = self.invoke("--no-llm", "--allow-egress")
        self.assertEqual(2, result.returncode)

    def test_check_surfaces_corrupt_index_instead_of_claiming_not_built(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            vault = self.make_vault(Path(directory))
            index_path = vault / ".vault-meta/bm25/index.json"
            index_path.parent.mkdir(parents=True)
            index_path.write_text("{corrupt json", encoding="utf-8")
            result = self.invoke("--vault", str(vault), "--check")
            self.assertNotEqual(0, result.returncode)
            self.assertIn("BM25_INDEX_CORRUPT", result.stderr)
            self.assertNotIn("not built yet", result.stdout)

    def test_apply_tolerates_zero_chunk_vault_cleanly(self) -> None:
        for with_empty_chunks_dir in (False, True):
            with (
                self.subTest(with_empty_chunks_dir=with_empty_chunks_dir),
                tempfile.TemporaryDirectory() as directory,
            ):
                vault = Path(directory) / "empty-vault"
                (vault / ".obsidian").mkdir(parents=True)
                (vault / "wiki").mkdir()
                (vault / ".raw").mkdir()
                if with_empty_chunks_dir:
                    (vault / ".vault-meta/chunks").mkdir(parents=True)
                result = self.invoke("--vault", str(vault), "--no-llm", "--apply")
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertIn("0 chunks", result.stdout)
                if with_empty_chunks_dir:
                    self.assertTrue((vault / ".vault-meta/bm25/index.json").is_file())


if __name__ == "__main__":
    unittest.main()
