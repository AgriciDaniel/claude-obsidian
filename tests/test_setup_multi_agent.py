#!/usr/bin/env python3
"""Hermetic tests for the safe multi-host skill-link installer."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/setup-multi-agent.sh"
SKILLS = sorted(path.parent.name for path in (ROOT / "skills").glob("*/SKILL.md"))


def link_all(root: Path, names: list[str] = SKILLS) -> None:
    """Links as version 3.1.1 made them: one per skill, to its absolute path."""
    root.mkdir(parents=True, exist_ok=True)
    for name in names:
        (root / name).symlink_to(ROOT / "skills" / name, target_is_directory=True)


def snapshot(root: Path) -> dict[str, str]:
    result = {}
    for path in sorted(root.rglob("*")):
        kind = os.readlink(path) if path.is_symlink() else "dir" if path.is_dir() else path.read_text()
        result[path.relative_to(root).as_posix()] = kind
    return result


class SetupMultiAgentTests(unittest.TestCase):
    def invoke(self, home: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
        environment = dict(os.environ)
        environment["HOME"] = str(home)
        return subprocess.run(
            ["bash", str(SCRIPT), *arguments],
            cwd=ROOT,
            env=environment,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )

    def test_default_is_no_write_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            result = self.invoke(home)
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertIn("Dry run only", result.stdout)
            self.assertFalse((home / ".codex").exists())

    def test_default_apply_writes_the_shared_folder_once_and_repeats_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            first = self.invoke(home, "--apply")
            self.assertEqual(0, first.returncode, first.stderr)
            shared = home / ".agents/skills"
            self.assertEqual(SKILLS, sorted(path.name for path in shared.iterdir()))
            for name in SKILLS:
                self.assertTrue((shared / name).is_symlink(), name)
                self.assertEqual(ROOT / "skills" / name, (shared / name).resolve())
            # One folder serves every host, so nothing else is created.
            self.assertEqual([".agents"], [path.name for path in home.iterdir()])
            before = snapshot(home)
            second = self.invoke(home, "--apply")
            self.assertEqual(0, second.returncode, second.stderr)
            self.assertEqual(len(SKILLS), second.stdout.count("READY shared"))
            self.assertNotIn("OLD LINKS", second.stdout)
            self.assertEqual(before, snapshot(home))
            self.assertEqual(0, self.invoke(home, "--check").returncode)

    def test_hosts_that_read_the_shared_folder_all_use_it(self) -> None:
        hosts = ("codex", "opencode", "gemini", "antigravity", "copilot", "devin",
                 "grok-build", "cursor", "windsurf")
        for host in hosts:
            with self.subTest(host=host), tempfile.TemporaryDirectory() as directory:
                home = Path(directory)
                result = self.invoke(home, "--apply", "--host", host)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual([".agents"], [path.name for path in home.iterdir()])
                self.assertEqual(len(SKILLS), len(list((home / ".agents/skills").iterdir())))
        with tempfile.TemporaryDirectory() as directory:
            result = self.invoke(
                Path(directory), "--apply", *(part for host in hosts for part in ("--host", host))
            )
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual(len(SKILLS), result.stdout.count("CREATED"))
            self.assertEqual(len(hosts) - 1, result.stdout.count("DEDUPLICATED"))

    def test_gemini_and_symlinked_roots_deduplicate_by_resolved_destination(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            # Explicit --host gemini installs into ~/.agents/skills.
            gemini_only = self.invoke(home, "--apply", "--host", "gemini")
            self.assertEqual(0, gemini_only.returncode, gemini_only.stderr)
            self.assertEqual(
                len(SKILLS),
                len(list((home / ".agents/skills").glob("*/SKILL.md"))),
            )
            self.assertFalse((home / ".gemini/skills").exists())

            # A symlinked destination root for another host deduplicates cleanly.
            (home / ".zcode").mkdir()
            (home / ".zcode/skills").symlink_to(
                home / ".agents/skills", target_is_directory=True
            )
            both = self.invoke(
                home, "--apply", "--host", "codex", "--host", "zcode"
            )
            self.assertEqual(0, both.returncode, both.stderr)
            self.assertEqual(len(SKILLS), both.stdout.count("READY"))
            self.assertIn("DEDUPLICATED zcode", both.stdout)

    def test_antigravity_ide_and_workspace_scopes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            ide = self.invoke(base, "--apply", "--host", "antigravity-ide")
            self.assertEqual(0, ide.returncode, ide.stderr)
            self.assertEqual(
                ROOT / "skills/wiki", (base / ".gemini/config/skills/wiki").resolve()
            )
            self.assertFalse((base / ".agents").exists())
            for host in ("antigravity", "copilot", "devin", "grok-build"):
                workspace = base / f"workspace-{host}"
                workspace.mkdir()
                applied = self.invoke(
                    base, "--apply", "--host", host, "--workspace", str(workspace)
                )
                self.assertEqual(0, applied.returncode, applied.stderr)
                self.assertEqual(
                    len(SKILLS), len(list((workspace / ".agents/skills").iterdir())), host
                )
            self.assertFalse((base / ".agents").exists())

    def test_host_all_covers_every_folder_without_a_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            workspace = base / "workspace"
            workspace.mkdir()
            result = self.invoke(
                base, "--apply", "--host", "all", "--workspace", str(workspace)
            )
            self.assertEqual(0, result.returncode, result.stderr)
            for root in (".agents/skills", ".gemini/config/skills", ".zcode/skills"):
                self.assertEqual(len(SKILLS), len(list((base / root).iterdir())), root)
            self.assertFalse((base / ".config").exists())
            self.assertEqual([], list(workspace.iterdir()))
            self.assertIn("NOTE --workspace was not used", result.stdout)
            self.assertNotIn("OLD LINKS", result.stdout)

    def test_upgrade_reports_old_links_and_never_deletes_them(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            workspace = home / "a project"
            old = (home / ".config/opencode/skills", home / ".gemini/skills",
                   home / ".gemini/config/skills", workspace / ".cursor/skills")
            for root in (home / ".agents/skills", *old):
                link_all(root)
            (old[0] / "mine").mkdir()
            before = snapshot(home)
            for mode in ("--dry-run", "--check", "--apply"):
                result = self.invoke(home, mode, "--workspace", str(workspace))
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual(before, snapshot(home), mode)
                self.assertEqual(len(old), result.stdout.count("OLD LINKS"))
            for root in old:
                self.assertIn(f"OLD LINKS {root} has {len(SKILLS)} links", result.stdout)
            self.assertIn("standalone Antigravity IDE", result.stdout)

            # The printed command works as printed, also with a space in the path.
            commands = [line.strip() for line in result.stdout.splitlines() if "--from" in line]
            self.assertEqual(len(old), len(commands))
            environment = dict(os.environ, HOME=str(home))
            for command in commands:
                subprocess.run(["bash", "-c", command + " --apply"], env=environment,
                               check=True, stdout=subprocess.DEVNULL)
            self.assertEqual(["mine"], [path.name for path in old[0].iterdir()])
            for root in old[1:]:
                self.assertEqual([], list(root.iterdir()), root)
            self.assertEqual(len(SKILLS), len(list((home / ".agents/skills").iterdir())))
            self.assertNotIn("OLD LINKS", self.invoke(home, "--workspace", str(workspace)).stdout)

    def test_a_folder_linked_to_the_shared_one_is_not_reported_as_old(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            link_all(home / ".agents/skills")
            (home / ".gemini").mkdir()
            (home / ".gemini/skills").symlink_to(home / ".agents/skills")
            result = self.invoke(home, "--check")
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertNotIn("OLD LINKS", result.stdout)

    def test_an_equivalent_link_is_ready(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            (home / "alias").symlink_to(ROOT)
            link_all(home / ".agents/skills", SKILLS[1:])
            (home / ".agents/skills" / SKILLS[0]).symlink_to(home / "alias/skills" / SKILLS[0])
            result = self.invoke(home, "--check")
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual(len(SKILLS), result.stdout.count("READY"))

    def test_uninstall_previews_then_removes_only_its_own_links(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            shared = home / ".agents/skills"
            other = home / "other"
            (other / "canvas").mkdir(parents=True)
            (other / "canvas/SKILL.md").write_text("foreign", encoding="utf-8")
            link_all(shared, [name for name in SKILLS if name not in ("wiki", "canvas")])
            for root in (".config/opencode/skills", ".gemini/skills",
                         ".gemini/config/skills", ".zcode/skills"):
                link_all(home / root)
            # A real folder and a foreign link with the names of our skills.
            (shared / "wiki").mkdir()
            (shared / "wiki/mine").write_text("preserve", encoding="utf-8")
            (shared / "canvas").symlink_to(other / "canvas")
            # A foreign broken link, a file, a link to the checkout itself and one
            # into the inside of a skill are not ours either.
            (shared / "broken").symlink_to(home / "nowhere/wiki")
            (shared / "notes.md").write_text("mine", encoding="utf-8")
            (shared / "checkout").symlink_to(ROOT)
            (shared / "references").symlink_to(ROOT / "skills/wiki/references")
            # A link to a skill that this checkout no longer has is ours.
            (shared / "retired").symlink_to(ROOT / "skills/retired-skill")
            foreign = {"wiki", "canvas", "broken", "notes.md", "checkout", "references"}
            product = sorted(path for path in (ROOT / "skills").rglob("*"))

            before = snapshot(home)
            preview = self.invoke(home, "--uninstall")
            self.assertEqual(0, preview.returncode, preview.stderr)
            self.assertEqual(before, snapshot(home))
            count = 5 * len(SKILLS) - 2 + 1
            self.assertEqual(count, preview.stdout.count("WOULD REMOVE"))
            self.assertIn(f"Dry run only: {count} links", preview.stdout)
            self.assertIn(f"KEPT {shared / 'wiki'}", preview.stdout)
            self.assertIn(f"KEPT {shared / 'canvas'}", preview.stdout)

            applied = self.invoke(home, "--uninstall", "--apply")
            self.assertEqual(0, applied.returncode, applied.stderr)
            self.assertEqual(count, applied.stdout.count("REMOVED"))
            self.assertEqual(foreign, {path.name for path in shared.iterdir()})
            after = snapshot(home)
            self.assertEqual(
                {key: value for key, value in before.items() if key in after}, after
            )
            self.assertEqual([], list((home / ".zcode/skills").iterdir()))
            self.assertEqual(product, sorted(path for path in (ROOT / "skills").rglob("*")))

            again = self.invoke(home, "--uninstall", "--apply")
            self.assertEqual(0, again.returncode, again.stderr)
            self.assertIn("No links to this checkout found", again.stdout)
            self.assertEqual(after, snapshot(home))

    def test_uninstall_leaves_links_to_another_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            shared = home / ".agents/skills"
            shared.mkdir(parents=True)
            for name in SKILLS:
                skill = home / "claude-obsidian/skills" / name
                skill.mkdir(parents=True)
                (skill / "SKILL.md").write_text("another checkout", encoding="utf-8")
                (shared / name).symlink_to(skill)
            before = snapshot(home)
            result = self.invoke(home, "--uninstall", "--apply")
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual(before, snapshot(home))

    def test_uninstall_never_works_inside_the_product(self) -> None:
        # The whole skills folder may be linked by hand. Its entries are the real
        # product folders, so nothing in it is a link to remove.
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            (home / ".agents").mkdir()
            (home / ".agents/skills").symlink_to(ROOT / "skills")
            result = self.invoke(home, "--uninstall", "--apply")
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertTrue((home / ".agents/skills").is_symlink())
            self.assertEqual(SKILLS, sorted(p.parent.name for p in (ROOT / "skills").glob("*/SKILL.md")))

    def test_uninstall_workspace_and_linked_workspace_folders(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            workspace = home / "workspace"
            outside = home / "outside"
            link_all(workspace / ".windsurf/skills")
            link_all(outside / "skills")
            (workspace / ".cursor").symlink_to(outside)
            result = self.invoke(home, "--uninstall", "--apply", "--workspace", str(workspace))
            self.assertEqual(2, result.returncode)
            self.assertIn("SKIPPED", result.stderr)
            self.assertEqual([], list((workspace / ".windsurf/skills").iterdir()))
            self.assertEqual(len(SKILLS), len(list((outside / "skills").iterdir())))

    def test_uninstall_refuses_unclear_arguments_without_writing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            link_all(home / ".agents/skills")
            (home / "alias").symlink_to(home / ".agents/skills")
            before = snapshot(home)
            for arguments in (
                ("--uninstall", "--apply", "--host", "zcode"),
                ("--uninstall", "--check"),
                ("--uninstall", "--apply", "--from", str(home / "alias")),
                ("--uninstall", "--apply", "--from", str(home / "missing")),
                ("--uninstall", "--apply", "--from", ""),
                ("--uninstall", "--apply", "--from", str(home), "--workspace", str(home)),
                ("--from", str(home)),
            ):
                with self.subTest(arguments=arguments):
                    result = self.invoke(home, *arguments)
                    self.assertEqual(2, result.returncode, result.stdout)
                    self.assertIn("ERROR", result.stderr)
                    self.assertEqual(before, snapshot(home))
            no_home = self.invoke(Path(""), "--uninstall", "--apply")
            self.assertEqual(2, no_home.returncode)

    def test_conflict_is_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            conflict = home / ".agents/skills/wiki"
            conflict.mkdir(parents=True)
            marker = conflict / "mine"
            marker.write_text("preserve", encoding="utf-8")
            result = self.invoke(home, "--apply", "--host", "codex")
            self.assertEqual(2, result.returncode)
            self.assertEqual("preserve", marker.read_text(encoding="utf-8"))
            self.assertTrue((home / ".agents/skills/save/SKILL.md").is_file())

    def test_zcode_host_installs_global_links(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            first = self.invoke(home, "--apply", "--host", "zcode")
            self.assertEqual(0, first.returncode, first.stderr)
            skill_root = home / ".zcode/skills"
            expected = sorted(
                path.parent.name for path in (ROOT / "skills").glob("*/SKILL.md")
            )
            discovered = sorted(
                path.parent.name for path in skill_root.glob("*/SKILL.md")
            )
            self.assertEqual(expected, discovered)
            for skill_name in expected:
                link = skill_root / skill_name
                self.assertTrue(link.is_symlink(), skill_name)
                self.assertEqual(ROOT / "skills" / skill_name, link.resolve())
            # ZCode is opt-in: the default hosts are not installed alongside it.
            self.assertFalse((home / ".agents/skills").exists())
            second = self.invoke(home, "--apply", "--host", "zcode")
            self.assertEqual(0, second.returncode, second.stderr)
            self.assertEqual(len(SKILLS), second.stdout.count("READY"))

    def test_zcode_host_conflict_is_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            conflict = home / ".zcode/skills/wiki"
            conflict.mkdir(parents=True)
            marker = conflict / "mine"
            marker.write_text("preserve", encoding="utf-8")
            result = self.invoke(home, "--apply", "--host", "zcode")
            self.assertEqual(2, result.returncode)
            self.assertEqual("preserve", marker.read_text(encoding="utf-8"))
            self.assertTrue((home / ".zcode/skills/save/SKILL.md").is_file())

    def test_old_workspace_hosts_keep_their_folders(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            workspace = base / "workspace"
            workspace.mkdir()
            applied = self.invoke(
                base,
                "--apply",
                "--host",
                "cursor",
                "--host",
                "windsurf",
                "--workspace",
                str(workspace),
            )
            self.assertEqual(0, applied.returncode, applied.stderr)
            for host in ("cursor", "windsurf"):
                skill_root = workspace / f".{host}/skills"
                self.assertEqual(
                    len(SKILLS),
                    len(list(skill_root.glob("*/SKILL.md"))),
                    host,
                )
                self.assertTrue((skill_root / "wiki").is_symlink())

    def test_workspace_parent_symlinks_cannot_redirect_apply(self) -> None:
        for symlink_component in (".cursor", ".cursor/skills"):
            with (
                self.subTest(component=symlink_component),
                tempfile.TemporaryDirectory() as directory,
            ):
                base = Path(directory)
                workspace = base / "workspace"
                outside = base / "outside"
                workspace.mkdir()
                outside.mkdir()
                link = workspace / symlink_component
                link.parent.mkdir(parents=True, exist_ok=True)
                link.symlink_to(outside, target_is_directory=True)
                preview = self.invoke(
                    base,
                    "--dry-run",
                    "--host",
                    "cursor",
                    "--workspace",
                    str(workspace),
                )
                self.assertEqual(2, preview.returncode)
                self.assertIn("parent is a symlink", preview.stderr)
                result = self.invoke(
                    base,
                    "--apply",
                    "--host",
                    "cursor",
                    "--workspace",
                    str(workspace),
                )
                self.assertEqual(2, result.returncode)
                self.assertIn("parent is a symlink", result.stderr)
                self.assertEqual([], list(outside.iterdir()))


if __name__ == "__main__":
    unittest.main()
