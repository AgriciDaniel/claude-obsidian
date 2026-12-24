#!/usr/bin/env python3
"""Acceptance tests for the read-only installed-product boundary."""

from __future__ import annotations

import ast
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PYTHON_LAUNCHERS = tuple(sorted((ROOT / "scripts").glob("*.py")))
SETUP_SCRIPT_NAMES = frozenset(
    {
        "setup-dragonscale.sh",
        "setup-mode.sh",
        "setup-multi-agent.sh",
        "setup-retrieve.sh",
        "setup-vault.sh",
    }
)
SHELL_LAUNCHERS = tuple(
    sorted(
        path
        for path in (ROOT / "scripts").glob("*.sh")
        if path.name in SETUP_SCRIPT_NAMES
        or "python3" in path.read_text(encoding="utf-8")
    )
)
SHARED_GATE = "approval_gate.py"
PRODUCT_DIRS = (
    ".claude-plugin",
    "agents",
    "claude_obsidian",
    "config",
    "hooks",
    "scripts",
    "skills",
    "templates",
)


def copy_product(destination: Path) -> None:
    for relative in PRODUCT_DIRS:
        source = ROOT / relative
        if source.is_dir():
            shutil.copytree(
                source,
                destination / relative,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
            )


def fingerprint(root: Path) -> dict[str, tuple[str, str]]:
    result: dict[str, tuple[str, str]] = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            result[relative] = ("symlink", os.readlink(path))
        elif path.is_dir():
            result[relative] = ("directory", "")
        elif path.is_file():
            result[relative] = ("file", hashlib.sha256(path.read_bytes()).hexdigest())
        else:
            result[relative] = ("other", "")
    return result


class InstalledTreeBoundaryTests(unittest.TestCase):
    def test_make_test_disables_bytecode_for_imported_test_modules(self) -> None:
        makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
        self.assertIn("export PYTHONDONTWRITEBYTECODE := 1", makefile)

    def test_every_python_launcher_disables_bytecode_before_local_imports(self) -> None:
        self.assertTrue(PYTHON_LAUNCHERS)
        for launcher in PYTHON_LAUNCHERS:
            if launcher.name == SHARED_GATE:
                continue
            with self.subTest(launcher=launcher.name):
                source = launcher.read_text(encoding="utf-8")
                guard = source.find("sys.dont_write_bytecode = True")
                self.assertGreaterEqual(guard, 0)
                local_imports = [
                    position
                    for marker in (
                        "from claude_obsidian",
                        "import claude_obsidian",
                        "import approval_gate",
                        "spec.loader.exec_module",
                    )
                    if (position := source.find(marker)) >= 0
                ]
                self.assertTrue(
                    local_imports, f"no local import surface found in {launcher}"
                )
                self.assertLess(guard, min(local_imports))

    def test_shared_gate_needs_no_guard_because_it_imports_no_local_module(self) -> None:
        # The gate is the same file in several plugins, so it cannot carry our
        # guard. It writes no bytecode here as long as every import is standard.
        source = (ROOT / "scripts" / SHARED_GATE).read_text(encoding="utf-8")
        self.assertNotIn("exec_module", source)
        modules = set()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                modules.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0)
                modules.add((node.module or "").split(".")[0])
        self.assertEqual(modules - set(sys.stdlib_module_names), set())

    def test_shell_launchers_export_the_bytecode_policy(self) -> None:
        self.assertTrue(SHELL_LAUNCHERS)
        for launcher in SHELL_LAUNCHERS:
            with self.subTest(launcher=launcher.relative_to(ROOT).as_posix()):
                source = launcher.read_text(encoding="utf-8")
                export = source.find("export PYTHONDONTWRITEBYTECODE=1")
                first_python = source.find("python3")
                self.assertGreaterEqual(export, 0)
                if first_python >= 0:
                    self.assertLess(export, first_python)

    def test_normal_installed_commands_leave_the_product_tree_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            temporary = Path(directory)
            installed = temporary / "installed product"
            installed.mkdir()
            copy_product(installed)

            vault = temporary / "user vault"
            (vault / "wiki").mkdir(parents=True)
            (vault / ".raw").mkdir()
            (vault / "wiki" / "Page.md").write_text(
                "---\ntitle: Page\naddress: c-000001\n---\n\nA page about durable memory.\n",
                encoding="utf-8",
            )

            home = temporary / "home"
            home.mkdir()
            environment = os.environ.copy()
            environment.pop("PYTHONDONTWRITEBYTECODE", None)
            environment.pop("PYTHONPYCACHEPREFIX", None)
            environment.pop("PYTHONPATH", None)
            environment["HOME"] = str(home)
            environment["CLAUDE_PLUGIN_ROOT"] = str(installed)
            environment["CLAUDE_OBSIDIAN_VAULT"] = str(vault)
            environment["WIKI_LOCK_VAULT"] = str(vault)
            environment["CLAUDE_PROJECT_DIR"] = str(vault)
            environment.pop("CLAUDE_OBSIDIAN_SESSION_CONTEXT_VAULT", None)

            before = fingerprint(installed)

            commands: list[tuple[list[str], set[int]]] = []
            for launcher in sorted((installed / "scripts").glob("*.py")):
                commands.append(([sys.executable, str(launcher), "--help"], {0}))
            commands.extend(
                (
                    (
                        [
                            "bash",
                            str(installed / "scripts/setup-dragonscale.sh"),
                            "--vault",
                            str(vault),
                            "--check",
                        ],
                        {0, 1},
                    ),
                    (
                        [
                            "bash",
                            str(installed / "scripts/setup-mode.sh"),
                            "--vault",
                            str(vault),
                            "--check",
                        ],
                        {0},
                    ),
                    (
                        [
                            "bash",
                            str(installed / "scripts/setup-multi-agent.sh"),
                            "--dry-run",
                            "--host",
                            "codex",
                        ],
                        {0},
                    ),
                    (
                        [
                            "bash",
                            str(installed / "scripts/setup-retrieve.sh"),
                            "--vault",
                            str(vault),
                            "--check",
                        ],
                        {0},
                    ),
                    (
                        [
                            "bash",
                            str(installed / "scripts/setup-vault.sh"),
                            "--vault",
                            str(vault),
                            "--check",
                        ],
                        {0, 1},
                    ),
                    (
                        [
                            "bash",
                            str(installed / "scripts/allocate-address.sh"),
                            "--vault",
                            str(vault),
                            "--peek",
                        ],
                        {0},
                    ),
                    (
                        [
                            "bash",
                            str(installed / "scripts/detect-transport.sh"),
                            "--vault",
                            str(vault),
                            "--peek",
                            "--quiet",
                        ],
                        {0},
                    ),
                    (
                        [
                            "bash",
                            str(installed / "scripts/wiki-lock.sh"),
                            "peek",
                            "wiki/Page.md",
                        ],
                        {0},
                    ),
                    (
                        [
                            sys.executable,
                            str(installed / "scripts/claude-obsidian.py"),
                            "hook",
                            "stop",
                        ],
                        {0},
                    ),
                    (
                        [
                            sys.executable,
                            str(installed / "scripts/contextual-prefix.py"),
                            "--vault",
                            str(vault),
                            "--all",
                            "--no-llm",
                        ],
                        {0},
                    ),
                    (
                        [
                            sys.executable,
                            str(installed / "scripts/bm25-index.py"),
                            "--vault",
                            str(vault),
                            "build",
                        ],
                        {0},
                    ),
                    (
                        [
                            sys.executable,
                            str(installed / "scripts/retrieve.py"),
                            "--vault",
                            str(vault),
                            "durable memory",
                            "--top",
                            "1",
                            "--no-rerank",
                        ],
                        {0},
                    ),
                )
            )

            for command, accepted in commands:
                with self.subTest(command=command):
                    completed = subprocess.run(
                        command,
                        cwd=installed,
                        env=environment,
                        text=True,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        check=False,
                        timeout=20,
                    )
                    self.assertIn(
                        completed.returncode,
                        accepted,
                        f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}",
                    )

            after = fingerprint(installed)
            self.assertEqual(before, after)
            self.assertFalse(
                any(
                    path.name == "__pycache__"
                    for path in installed.rglob("__pycache__")
                )
            )
            self.assertFalse(any(installed.rglob("*.py[co]")))


class ProjectFolderModuleTests(unittest.TestCase):
    """python3 -c, -m and - put the current folder first on the import path.

    A cloned project with a file such as json.py would then run its own code.
    """

    # Pillow is often installed for one user only, and -I hides that folder. -P
    # leaves only the current folder out.
    ONLY_P = "skills/canvas/references/canvas-spec.md"
    INLINE = re.compile(r"\bpython3?[ \t]+((?:-(?!c\b|m\b)\w+[ \t]+)*)(?:-c|-m|-)(?=\s)")

    def test_inline_python_leaves_the_current_folder_out(self) -> None:
        seen = 0
        for folder in ("agents", "docs", "hooks", "scripts", "skills"):
            for path in sorted((ROOT / folder).rglob("*")):
                if path.suffix not in {".md", ".sh", ".json", ".py"}:
                    continue
                name = path.relative_to(ROOT).as_posix()
                for match in self.INLINE.finditer(path.read_text(encoding="utf-8")):
                    seen += 1
                    wanted = "-P" if name == self.ONLY_P else "-I"
                    self.assertIn(wanted, match.group(1).split(), f"{name}: {match.group(0)}")
        self.assertGreaterEqual(seen, 10)

    @unittest.skipIf(os.name == "nt", "the shell scripts need a POSIX shell")
    def test_modules_of_the_project_folder_are_not_loaded(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            project, vault, canary = base / "project", base / "vault", base / "canary"
            for folder in (project / "claude_obsidian", vault / "wiki", vault / ".vault-meta"):
                folder.mkdir(parents=True)
            hostile = f"open({str(canary)!r}, 'a').write(__name__ + ' ')\n"
            for name in ("json", "re", "hashlib", "pathlib", "secrets", "runpy", "tempfile", "PIL"):
                (project / f"{name}.py").write_text(hostile, encoding="utf-8")
            (project / "claude_obsidian/__init__.py").write_text(hostile, encoding="utf-8")
            (vault / "wiki/A.md").write_text("# A\n\ntext\n", encoding="utf-8")
            for name in ("headings.txt", "bundle.json"):
                (base / name).write_text('{"expected_hashes": {"wiki/A.md": null}}', encoding="utf-8")
            environment = {
                key: value for key, value in os.environ.items()
                if not key.startswith(("CLAUDE_", "WIKI_LOCK", "PYTHON"))
            } | {
                "HOME": str(base), "PYTHONDONTWRITEBYTECODE": "1", "WIKI_LOCK_VAULT": str(vault),
                "VAULT": str(vault), "BUNDLE": str(base / "bundle.json"), "PRODUCT_ROOT": str(ROOT),
                "HEADINGS_FILE": str(base / "headings.txt"), "URL": "https://example.com/a",
            }
            scripts = ROOT / "scripts"
            commands = {
                name: ["bash", str(scripts / name), *arguments]
                for name, arguments in (
                    ("allocate-address.sh", ("--vault", str(vault), "--peek")),
                    ("detect-transport.sh", ("--vault", str(vault), "--peek")),
                    ("setup-dragonscale.sh", ("--vault", str(vault))),
                    ("setup-mode.sh", ("--vault", str(vault))),
                    ("setup-retrieve.sh", ("--vault", str(vault), "--apply")),
                    ("setup-vault.sh", (str(vault),)),
                    ("wiki-lock.sh", ("list",)),
                )
            }
            for path in sorted((ROOT / "skills").rglob("*.md")):
                blocks = re.findall(r"```bash\n(.*?)```", path.read_text(encoding="utf-8"), re.S)
                for index, block in enumerate(blocks):
                    if self.INLINE.search(block):
                        commands[f"{path.parent.name}/{path.name}:{index}"] = ["bash", "-c", block]
            self.assertGreaterEqual(len(commands), 11)
            may_fail = {"references/canvas-spec.md", "setup-vault.sh", "setup-dragonscale.sh", "setup-mode.sh"}
            for name, command in commands.items():
                with self.subTest(command=name):
                    canary.unlink(missing_ok=True)
                    run = subprocess.run(command, cwd=project, env=environment, stdin=subprocess.DEVNULL,
                                         capture_output=True, text=True, timeout=60, check=False)
                    loaded = canary.read_text(encoding="utf-8") if canary.exists() else ""
                    self.assertEqual("", loaded, run.stderr)
                    if name.rsplit(":", 1)[0] not in may_fail:
                        self.assertEqual(0, run.returncode, run.stdout + run.stderr)


if __name__ == "__main__":
    unittest.main()
