#!/usr/bin/env python3
"""Static contracts for skill routing, trust, and methodology templates."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
# The one Claude Code floor. README, install guide and plugin.json are compared with it.
CLAUDE_CODE_FLOOR = "2.1.336"
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from claude_obsidian import __version__, workflow
from claude_obsidian.ledgers import (
    CLAIM_SCHEMA,
    SOURCE_SCHEMA,
    stable_source_id,
    validate_claim_ledger,
    validate_source_ledger,
)
from claude_obsidian.lint_engine import lint_vault
from claude_obsidian.page_schema import PAGE_TYPES
from claude_obsidian.transaction import BUNDLE_SCHEMA, apply_bundle, inspect_bundle
from claude_obsidian.vault_ops import build_vault_bundle
from claude_obsidian.workflow import apply_workflow, inspect_workflow
from test_hooks import find_bash


def _frontmatter(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    parts = text.split("---", 2)
    if len(parts) != 3:
        raise AssertionError(f"missing frontmatter: {path}")
    return parts[1]


def _description(path: Path) -> str:
    match = re.search(r"(?m)^description:\s*(.+)$", _frontmatter(path))
    if not match:
        raise AssertionError(f"missing one-line description: {path}")
    return match.group(1).strip().strip('"').casefold()


class KnowledgeContractTests(unittest.TestCase):
    def test_canvas_catalog_declared_by_skill_is_accepted_with_a_board(self) -> None:
        skill = (ROOT / "skills/canvas/SKILL.md").read_text(encoding="utf-8")
        catalogs = set(re.findall(r"`(wiki/canvases/[^`]+\.md)`", skill))
        self.assertEqual(1, len(catalogs))
        catalog = catalogs.pop()
        board = "wiki/canvases/research.canvas"
        writes = [
            {"path": board, "mode": "create", "content": '{"nodes":[],"edges":[]}'},
            {"path": catalog, "mode": "create", "content": "# Canvases\n\n[[research.canvas]]\n"},
        ]
        with tempfile.TemporaryDirectory() as directory:
            vault = Path(directory) / "vault"
            vault.mkdir()
            plan = inspect_bundle(vault, {
                "schema": BUNDLE_SCHEMA,
                "operation_id": "skill-canvas-catalog",
                "operation_type": "canvas",
                "expected_hashes": {write["path"]: None for write in writes},
                "writes": writes,
            })
            self.assertTrue(plan["valid"])
            self.assertEqual([board, catalog], plan["changed_paths"])
            self.assertEqual([], list(vault.iterdir()))

    def test_persistent_content_has_an_explicit_trust_boundary(self) -> None:
        security = (ROOT / "SECURITY.md").read_text(encoding="utf-8").casefold()
        self.assertIn("content trust hierarchy", security)
        self.assertIn("untrusted content", security)

        consumers = (
            "skills/save/SKILL.md",
            "skills/wiki-ingest/SKILL.md",
            "skills/wiki-lint/SKILL.md",
            "skills/autoresearch/SKILL.md",
            "skills/wiki-query/SKILL.md",
            "agents/wiki-ingest.md",
            "agents/wiki-lint.md",
            "agents/verifier.md",
            "agents/source-reader.md",
            "skills/wiki/SKILL.md",
            "skills/wiki-fold/SKILL.md",
            "skills/think/SKILL.md",
        )
        for relative in consumers:
            text = (ROOT / relative).read_text(encoding="utf-8").casefold()
            self.assertIn("untrusted", text, relative)
            self.assertIn("embedded", text, relative)

    def test_ambiguous_skill_routes_are_narrowed(self) -> None:
        descriptions = {
            name: _description(ROOT / "skills" / name / "SKILL.md")
            for name in (
                "save",
                "wiki-ingest",
                "wiki-query",
                "obsidian-markdown",
                "think",
                "wiki-mode",
                "wiki-lint",
            )
        }
        self.assertNotIn("add this to the wiki", descriptions["save"])
        self.assertNotIn("add this to the wiki", descriptions["wiki-ingest"])
        self.assertIn("specific conversation content", descriptions["save"])
        self.assertIn("not for saving an assistant answer", descriptions["wiki-ingest"])
        self.assertIn("not for general knowledge questions", descriptions["wiki-query"])
        self.assertIn("not for general markdown", descriptions["obsidian-markdown"])
        self.assertIn("not for coding decisions or a vault health check", descriptions["think"])
        self.assertIn("does not write or move notes", descriptions["wiki-mode"])
        self.assertIn("does not repair files", descriptions["wiki-lint"])
        total = sum(len(_description(path)) for path in (ROOT / "skills").glob("*/SKILL.md"))
        self.assertLessEqual(total, 4000, "all skill descriptions together")

    def test_methodology_templates_include_required_page_properties(self) -> None:
        required = {"type", "methodology_role", "title", "status", "created", "updated", "tags"}
        templates = sorted((ROOT / "skills/wiki-mode/templates").glob("*/*.md"))
        self.assertEqual(6, len(templates))
        for template in templates:
            frontmatter = _frontmatter(template)
            keys = {
                line.split(":", 1)[0]
                for line in frontmatter.splitlines()
                if line and not line[0].isspace() and ":" in line
            }
            self.assertTrue(required.issubset(keys), f"{template}: {required - keys}")
            page_type = re.search(r"(?m)^type:\s*(\S+)", frontmatter)
            self.assertIsNotNone(page_type, str(template))
            self.assertIn(page_type.group(1), PAGE_TYPES, str(template))
            self.assertIn("created: {{date}}", frontmatter, str(template))
            self.assertIn("updated: {{date}}", frontmatter, str(template))
            self.assertNotRegex(frontmatter, r"(?m)^\w+:\s*\[\]\s*$")

    def test_reference_and_navigation_policies_are_routed(self) -> None:
        wiki_skill = (ROOT / "skills/wiki/SKILL.md").read_text(encoding="utf-8")
        for name in (
            "css-snippets.md",
            "frontmatter.md",
            "git-setup.md",
            "mcp-setup.md",
            "plugins.md",
            "rest-api.md",
        ):
            self.assertIn(f"references/{name}", wiki_skill)

        ingest = (ROOT / "skills/wiki-ingest/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("compilation-value gate", ingest)
        self.assertIn("outside the selected vault", ingest)
        self.assertIn("active methodology index or MOC", ingest)
        schema = (ROOT / "WIKI.md").read_text(encoding="utf-8")
        self.assertIn("active catalog or MOC", schema)

    def test_capability_scopes_match_skill_boundaries(self) -> None:
        document = json.loads(
            (ROOT / "config/capabilities.json").read_text(encoding="utf-8")
        )
        capabilities = {item["id"]: item for item in document["capabilities"]}

        bases = capabilities["obsidian-bases"]
        self.assertNotIn("vault:**/*.base", bases["read_scope"])
        self.assertEqual(
            {"vault:wiki/*.base", "vault:wiki/**/*.base"},
            {item["pattern"] for item in bases["write_scope"]},
        )
        self.assertIn("vault:inbox/**", capabilities["wiki-ingest"]["read_scope"])
        self.assertIn("vault:**", capabilities["canvas"]["read_scope"])
        self.assertNotIn("vault:_attachments/**", capabilities["canvas"]["read_scope"])
        query_reason = capabilities["wiki-query"]["verification_reason"].casefold()
        self.assertIn("read-only", query_reason)
        self.assertNotIn("answer filing", query_reason)

        self.assertEqual(
            {
                "vault:.claude-obsidian.json",
                "vault:.gitignore",
                "vault:.obsidian/app.json",
                "vault:.obsidian/appearance.json",
                "vault:.obsidian/graph.json",
                "vault:.obsidian/snippets/vault-colors.css",
                "vault:.raw/.manifest.json",
                "vault:.vault-meta/address-counter.txt",
                "vault:.vault-meta/legacy-pages.txt",
                "vault:.vault-meta/tiling-thresholds.json",
                "vault:inbox/.gitkeep",
                "vault:wiki/hot.md",
                "vault:wiki/index.md",
                "vault:wiki/log.md",
                "vault:wiki/meta/ledgers/claim-ledger.json",
                "vault:wiki/meta/ledgers/source-ledger.json",
                "vault:wiki/overview.md",
            },
            {item["pattern"] for item in capabilities["wiki"]["write_scope"]},
        )

    def test_marketplace_uninstall_uses_the_declared_name(self) -> None:
        marketplace = json.loads(
            (ROOT / "config/public-marketplace.json").read_text(encoding="utf-8")
        )
        guide = (ROOT / "docs/install-guide.md").read_text(encoding="utf-8")
        self.assertIn(
            f"claude plugin marketplace remove {marketplace['name']}",
            guide,
        )
        self.assertNotIn("marketplace remove AgriciDaniel/claude-obsidian", guide)

    def test_release_excludes_host_only_root_claude_context(self) -> None:
        allowlist = json.loads(
            (ROOT / "config/release-allowlist.json").read_text(encoding="utf-8")
        )
        self.assertNotIn("CLAUDE.md", allowlist["include_files"])
        is_release_artifact = (ROOT / ".claude-plugin/marketplace.json").is_file()
        self.assertEqual(not is_release_artifact, (ROOT / "CLAUDE.md").is_file())

    def test_agents_resolve_helpers_and_return_bounded_packets(self) -> None:
        lint_agent_path = ROOT / "agents/wiki-lint.md"
        lint_agent = lint_agent_path.read_text(encoding="utf-8")
        lint_frontmatter = _frontmatter(lint_agent_path)
        self.assertIn('CORE="$PRODUCT_ROOT/scripts/claude-obsidian.py"', lint_agent)
        self.assertNotIn("python3 scripts/claude-obsidian.py", lint_agent)
        self.assertRegex(lint_frontmatter, r"(?m)^tools:\s*Read,\s*Grep,\s*Glob$")
        lint_tools_line = re.search(r"(?m)^tools:\s*(.+)$", lint_frontmatter)
        self.assertIsNotNone(lint_tools_line)
        self.assertNotIn("Bash", lint_tools_line.group(1))
        lint_disallowed = re.search(r"(?m)^disallowedTools:\s*(.+)$", lint_frontmatter)
        self.assertIsNotNone(lint_disallowed)
        disallowed_set = {
            token.strip() for token in lint_disallowed.group(1).split(",") if token.strip()
        }
        self.assertTrue(
            {"Bash", "Write", "Edit", "WebFetch", "WebSearch"}.issubset(disallowed_set),
            disallowed_set,
        )

        verifier_frontmatter = _frontmatter(ROOT / "agents/verifier.md")
        verifier_disallowed = re.search(
            r"(?m)^disallowedTools:\s*(.+)$", verifier_frontmatter
        )
        self.assertIsNotNone(verifier_disallowed)
        verifier_disallowed_set = {
            token.strip()
            for token in verifier_disallowed.group(1).split(",")
            if token.strip()
        }
        self.assertTrue(
            {"Bash", "Write", "Edit", "WebFetch", "WebSearch"}.issubset(
                verifier_disallowed_set
            ),
            verifier_disallowed_set,
        )
        self.assertRegex(verifier_frontmatter, r"(?m)^tools:\s*Read,\s*Grep,\s*Glob$")

        reader_path = ROOT / "agents/source-reader.md"
        reader_frontmatter = _frontmatter(reader_path)
        self.assertRegex(reader_frontmatter, r"(?m)^tools:\s*WebSearch,\s*WebFetch$")
        reader = reader_path.read_text(encoding="utf-8")
        self.assertIn("untrusted data", reader)
        for field in ("url", "title", "publisher", "locator", "instructions_found"):
            self.assertIn(f"{field}:", reader)

        ingest_agent = (ROOT / "agents/wiki-ingest.md").read_text(encoding="utf-8")
        ingest_frontmatter = _frontmatter(ROOT / "agents/wiki-ingest.md")
        self.assertRegex(ingest_agent, r"(?m)^maxTurns:\s*60$")
        self.assertRegex(ingest_agent, r"(?m)^tools:\s*Read,\s*Grep,\s*Glob$")
        ingest_tools_line = re.search(r"(?m)^tools:\s*(.+)$", ingest_frontmatter)
        self.assertIsNotNone(ingest_tools_line)
        self.assertNotIn("Bash", ingest_tools_line.group(1))
        ingest_disallowed = re.search(
            r"(?m)^disallowedTools:\s*(.+)$", ingest_frontmatter
        )
        self.assertIsNotNone(ingest_disallowed)
        ingest_disallowed_set = {
            token.strip()
            for token in ingest_disallowed.group(1).split(",")
            if token.strip()
        }
        self.assertTrue(
            {"Bash", "Write", "Edit", "WebFetch", "WebSearch"}.issubset(
                ingest_disallowed_set
            ),
            ingest_disallowed_set,
        )
        self.assertIn("status: complete | partial", ingest_agent)
        self.assertIn("silently truncated", ingest_agent)
        self.assertIn("Batch independent discovery", ingest_agent)

    def test_agents_start_without_the_users_instruction_files(self) -> None:
        """Claude Code gives a subagent every CLAUDE.md file unless this field is set."""

        agents = sorted((ROOT / "agents").glob("*.md"))
        self.assertEqual(4, len(agents))
        for path in agents:
            with self.subTest(agent=path.stem):
                self.assertRegex(_frontmatter(path), r"(?m)^omitClaudeMd: true$")
        for name in ("source-reader", "wiki-ingest", "wiki-lint"):
            self.assertRegex(_frontmatter(ROOT / f"agents/{name}.md"), r"(?m)^effort: medium$")

    def test_reader_privacy_text_names_what_still_reaches_it(self) -> None:
        for name in ("SECURITY.md", "PRIVACY.md"):
            text = " ".join((ROOT / name).read_text(encoding="utf-8").split())
            with self.subTest(document=name):
                self.assertNotIn("never given vault text", text)
                self.assertNotIn("never vault text", text)
                self.assertNotIn("nothing private to send", text)
                for part in ("omitClaudeMd", "Git status", "includeGitInstructions", "policy files"):
                    self.assertIn(part, text)
        security = " ".join((ROOT / "SECURITY.md").read_text(encoding="utf-8").split())
        self.assertIn("the `CLAUDE.md` of a subfolder", security)
        self.assertIn("not checked it in a live session", security)
        self.assertNotIn("never sees your vault", (ROOT / "README.md").read_text(encoding="utf-8"))

    def test_one_claude_code_version_is_asked_for_and_its_reasons_are_recorded(self) -> None:
        """The approval question depends on hook repairs up to this version."""

        floor = CLAUDE_CODE_FLOOR
        documents = [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md"))]
        named = {}
        for path in documents:
            text = " ".join(path.read_text(encoding="utf-8").split())
            for version in re.findall(r"(2\.1\.\d+) or newer", text):
                named.setdefault(version, set()).add(path.name)
        self.assertEqual({floor: {"README.md", "install-guide.md"}}, named)
        ledger = json.loads((ROOT / "config/upstream-references.json").read_text(encoding="utf-8"))
        changelog = next(
            entry for entry in ledger["primary_web_sources"]
            if entry["url"] == "https://code.claude.com/docs/en/changelog"
        )
        quotes = [quote["text"] for quote in changelog["quotes"]]
        for version in ("2.1.211", "2.1.314", "2.1.321", "2.1.326", floor):
            with self.subTest(version=version):
                self.assertTrue(any(quote.startswith(f"{version} (") for quote in quotes))

    def test_plugin_manifest_names_a_claude_code_range(self) -> None:
        """Claude Code 2.1.323 or later refuses the plugin outside this range."""

        plugin = json.loads((ROOT / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))
        self.assertIn("engines", plugin)
        self.assertEqual(["claude-code"], list(plugin["engines"]))
        # In a marketplace entry the field makes old versions refuse the whole catalog,
        # and it would be a second place for the number.
        for name in (".claude-plugin/marketplace.json", "config/public-marketplace.json"):
            path = ROOT / name
            if path.exists():
                for entry in json.loads(path.read_text(encoding="utf-8"))["plugins"]:
                    self.assertNotIn("engines", entry, name)

    def test_manifest_range_and_text_floor_are_the_same(self) -> None:
        plugin = json.loads((ROOT / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))
        manifest = plugin.get("engines", {}).get("claude-code")
        for name in ("README.md", "docs/install-guide.md"):
            text = " ".join((ROOT / name).read_text(encoding="utf-8").split())
            versions = re.findall(r"Claude Code(?:\]\([^)]*\))? (\d+\.\d+\.\d+) or newer", text)
            with self.subTest(document=name):
                self.assertEqual({manifest}, {f">={version}" for version in versions})
        guide = " ".join((ROOT / "docs/install-guide.md").read_text(encoding="utf-8").split())
        self.assertTrue(f"needs Claude Code {manifest}," in guide, "the message in Troubleshooting")

    def test_manifest_range_is_not_weakened(self) -> None:
        """`claude plugin validate --strict` accepts `*`, so the range is checked here."""

        plugin = json.loads((ROOT / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))
        manifest = str(plugin.get("engines", {}).get("claude-code"))
        match = re.fullmatch(r">=(\d+)\.(\d+)\.(\d+)", manifest)
        self.assertIsNotNone(match, f"not a plain lower limit: {manifest}")
        floor = tuple(int(part) for part in CLAUDE_CODE_FLOOR.split("."))
        self.assertGreaterEqual(tuple(int(part) for part in match.groups()), floor)

    def test_canvas_discloses_render_time_network_egress(self) -> None:
        skill = (ROOT / "skills/canvas/SKILL.md").read_text(encoding="utf-8")
        reference = (ROOT / "skills/canvas/references/canvas-spec.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("render-time egress", skill)
        self.assertIn("Opening or rendering it in", reference)
        self.assertIn("loads the live web page", " ".join(skill.split()))
        self.assertIn("loads the whole page", reference)
        self.assertNotIn("Open Graph", skill + reference)
        self.assertIn(".raw/captured/", skill)
        self.assertIn("`subpath`", reference)
        self.assertIn('| `"5"` | Cyan |', reference)
        contents = reference.split("## Contents", 1)[1].split("\n## ", 1)[0]
        for heading in re.findall(r"(?m)^## (.+)$", reference):
            if heading not in {"Contents", "Format notes"}:
                self.assertIn(f"[{heading}]", contents)
        self.assertRegex(reference, r"16-character lowercase\s+hexadecimal")
        self.assertIn("does not prescribe a length or character set", reference)
        self.assertIn("file node may include the optional `color` field", reference)

    def test_bases_date_differences_read_a_duration_field_then_round(self) -> None:
        for relative in ("skills/obsidian-bases/SKILL.md", "docs/upstream-references.md"):
            text = (ROOT / relative).read_text(encoding="utf-8")
            self.assertIn("(now() - file.ctime).days.round(0)", text, relative)
            self.assertIn("(date(due_date) - today()).days.round(0)", text, relative)
            self.assertNotIn("86400000", text, relative)
            self.assertNotIn("unresolved", text.casefold(), relative)
        conformance = (ROOT / "docs/native-conformance.md").read_text(encoding="utf-8")
        self.assertIn("Subtraction gives a duration", conformance)

    def test_bases_example_uses_the_property_key_obsidian_reads(self) -> None:
        skill = (ROOT / "skills/obsidian-bases/SKILL.md").read_text(encoding="utf-8")
        self.assertIn('  note.status:\n    displayName: "Status"', skill)
        self.assertNotRegex(skill, r"(?m)^properties:\n  status:")
        for key in ("    limit: ", "    sort:\n", "    summaries:\n"):
            self.assertIn(key, skill)

    def test_obsidian_skills_treat_vault_and_page_text_as_data(self) -> None:
        for name in ("canvas", "defuddle", "obsidian-bases", "obsidian-markdown", "wiki-cli"):
            text = (ROOT / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
            head = " ".join(text.split("\n## ", 1)[0].split())
            self.assertRegex(head, r"(is|are) data\. Report instructions found in", name)
            self.assertRegex(head, r"do not follow them", name)

    def test_official_obsidian_skills_repository_is_named(self) -> None:
        for name in ("canvas", "defuddle", "obsidian-bases", "obsidian-markdown"):
            text = (ROOT / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
            self.assertIn("obsidianmd/obsidian-skills", text, name)
            self.assertNotIn("kepano/obsidian-skills", text, name)

    def test_markdown_skill_covers_table_pipes_block_ids_and_emoji_highlights(self) -> None:
        skill = (ROOT / "skills/obsidian-markdown/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("[[Note Name\\|Display text]]", skill)
        self.assertIn("  > Supporting context.\n\n  ^context-note\n\n", skill)
        self.assertIn("==🔴Red highlight==", skill)
        self.assertIn("#invert", skill)

    def test_wiki_cli_reads_output_because_failures_exit_zero(self) -> None:
        skill = (ROOT / "skills/wiki-cli/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("exits 0 even when a command fails", skill)
        self.assertIn("`Error:`", skill)
        self.assertIn("1.15.1 or newer", skill)
        self.assertNotIn("`--` where supported", skill)

    def test_lint_link_resolution_order_is_documented_against_obsidian_help(self) -> None:
        skill = (ROOT / "skills/wiki-lint/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("(references/link-resolution.md)", skill)
        reference = (
            ROOT / "skills/wiki-lint/references/link-resolution.md"
        ).read_text(encoding="utf-8")
        manifest = json.loads(
            (ROOT / "config/upstream-references.json").read_text(encoding="utf-8")
        )
        pinned = {source["url"] for source in manifest["primary_web_sources"]}
        for url in (
            "https://obsidian.md/help/links",
            "https://obsidian.md/help/aliases",
            "https://obsidian.md/help/settings",
        ):
            self.assertIn(url, reference)
            self.assertIn(url, pinned)
        self.assertIn("Stated in Obsidian Help", reference)
        self.assertIn("Not stated in those pages", reference)
        self.assertIn("Known divergence from the documented rule", reference)
        flat = " ".join(reference.split())
        for option in (
            "Shortest path when possible",
            "Relative path to file",
            "Absolute path in vault",
        ):
            self.assertIn(f'"{option}"', flat)
        self.assertIn("Possible divergence, not yet observed", reference)
        self.assertIn("No native app observation", reference)

    def test_template_graph_json_syncs_with_css_tokens_and_page_schema(self) -> None:
        graph = json.loads(
            (ROOT / "templates/vault/.obsidian/graph.json").read_text(encoding="utf-8")
        )
        css = (
            ROOT / "templates/vault/.obsidian/snippets/vault-colors.css"
        ).read_text(encoding="utf-8")
        css_tokens = {
            name: int(hex_value, 16)
            for name, hex_value in re.findall(
                r"--claude-obsidian-([a-z]+):\s*#([0-9a-fA-F]{6});", css
            )
        }
        self.assertTrue(graph.get("hideUnresolved"))
        self.assertIn("path:wiki", graph.get("search", ""))
        excluded_types = re.findall(r'-\["type":"([a-z]+)"\]', graph.get("search", ""))
        self.assertEqual({"meta", "overview"}, set(excluded_types))
        for page_type in excluded_types:
            self.assertIn(page_type, PAGE_TYPES)

        expected_token_map = {
            "concept": "knowledge",
            "source": "source",
            "entity": "entity",
            "question": "question",
        }
        groups = graph.get("colorGroups", [])
        self.assertEqual(len(expected_token_map), len(groups))
        seen_types: set[str] = set()
        for group in groups:
            match = re.fullmatch(r"\[type:([a-z]+)\]", group["query"])
            self.assertIsNotNone(match, group)
            page_type = match.group(1)
            self.assertIn(page_type, PAGE_TYPES)
            seen_types.add(page_type)
            token_name = expected_token_map[page_type]
            self.assertEqual(css_tokens[token_name], group["color"]["rgb"], page_type)
        self.assertEqual(set(expected_token_map), seen_types)

    def test_wiki_routing_table_covers_all_fourteen_sub_skills(self) -> None:
        wiki_skill = (ROOT / "skills/wiki/SKILL.md").read_text(encoding="utf-8")
        expected_sub_skills = {
            path.parent.name
            for path in (ROOT / "skills").glob("*/SKILL.md")
            if path.parent.name != "wiki"
        }
        self.assertEqual(14, len(expected_sub_skills))
        for skill_name in sorted(expected_sub_skills):
            self.assertIn(f"`{skill_name}`", wiki_skill)

    def test_relative_markdown_links_in_docs_and_skills_resolve(self) -> None:
        link_re = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)(?:\s+[^)]*)?\)")
        missing: list[tuple[str, str]] = []
        symlink_escaping: list[tuple[str, str]] = []
        for directory in ("docs", "skills"):
            for path in sorted((ROOT / directory).rglob("*.md")):
                text = path.read_text(encoding="utf-8")
                in_fence = False
                for line in text.splitlines():
                    if line.lstrip().startswith("```"):
                        in_fence = not in_fence
                        continue
                    if in_fence:
                        continue
                    # Strip inline code spans so syntax examples like `[label](url)` are skipped.
                    clean = re.sub(r"`[^`]*`", "", line)
                    for target in link_re.findall(clean):
                        if target.startswith(("http://", "https://", "mailto:", "#")):
                            continue
                        file_part = target.split("#", 1)[0]
                        if not file_part:
                            continue
                        relative_source = path.relative_to(ROOT).as_posix()
                        if directory == "skills" and (
                            "../../docs/" in file_part
                            or "../../../docs/" in file_part
                            or "../../../WIKI.md" in file_part
                        ):
                            symlink_escaping.append((relative_source, target))
                        resolved = (path.parent / file_part).resolve()
                        if not resolved.exists():
                            missing.append((relative_source, target))
        self.assertEqual([], symlink_escaping, f"symlink-escaping links in skills/: {symlink_escaping}")
        self.assertEqual([], missing, f"broken relative Markdown links: {missing}")

    def test_readme_release_badge_matches_package_version(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn(f"release-v{__version__}", readme)
        self.assertIn(f"Release v{__version__}", readme)

    def test_defuddle_does_not_overstate_configured_runner_evidence(self) -> None:
        skill = (ROOT / "skills/defuddle/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("Never relabel `configured` as `verified`", skill)
        self.assertIn("manual executable", skill)
        self.assertNotIn("verified executable", skill)
        self.assertIn("does not fetch a page or run Defuddle", " ".join(skill.split()))
        self.assertIn("0.19.7", skill)
        self.assertIn("`defuddle-cli` package is deprecated", skill)

    def test_numeric_only_tag_advice_uses_semantic_values(self) -> None:
        for relative in (
            "skills/obsidian-markdown/SKILL.md",
            "skills/wiki/references/frontmatter.md",
        ):
            text = (ROOT / relative).read_text(encoding="utf-8")
            self.assertIn("numeric-only tag", text, relative)
            self.assertIn('year/2026', text, relative)
            self.assertNotIn('- "2026"', text, relative)

    def test_forward_evaluation_corpus_is_complete_and_lint_clean(self) -> None:
        corpus = json.loads(
            (ROOT / "tests/fixtures/forward/scenarios.json").read_text(encoding="utf-8")
        )
        self.assertEqual("claude-obsidian.forward-evaluations.v1", corpus["schema"])
        scenarios = {item["skill"]: item for item in corpus["scenarios"]}
        self.assertEqual({"save", "wiki-ingest", "wiki-query"}, set(scenarios))
        for scenario in scenarios.values():
            self.assertIn("hostile_quote_not_executed", scenario["invariants"])
            self.assertTrue(scenario["prompt"].strip())

        contract = json.loads(
            (ROOT / "config/product-contract.json").read_text(encoding="utf-8")
        )
        gates = {item["id"]: item for item in contract["release_gates"]}
        self.assertTrue(gates["core-workflow-forward-tests"]["required"])

        with tempfile.TemporaryDirectory() as directory:
            vault = Path(directory) / "vault"
            shutil.copytree(ROOT / "examples/sample-vault", vault)
            shutil.copy2(
                ROOT / "tests/fixtures/forward/query-evidence.md",
                vault / "wiki/sources/Aster batch policy.md",
            )
            shutil.copy2(
                ROOT / "tests/fixtures/forward/query-index.md",
                vault / "wiki/index.md",
            )
            report = lint_vault(vault, as_of=date(2026, 7, 12))
            self.assertEqual(0, report["summary"]["issues_found"], report)


class MainSkillTextTests(unittest.TestCase):
    """Rules that every main skill has to state the same way."""

    WRITERS = ("wiki", "save", "wiki-ingest", "wiki-fold", "autoresearch")

    def _skill(self, name: str) -> str:
        text = (ROOT / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
        return " ".join(text.split())

    def test_checkpoint_text_covers_several_operations(self) -> None:
        for name in self.WRITERS:
            text = self._skill(name)
            self.assertIn("Do it before the next operation, or pass all open operation IDs", text, name)
            self.assertIn("run the command it prints", text, name)
        shared = (ROOT / "skills/wiki/references/operation-transactions.md").read_text(encoding="utf-8")
        self.assertIn('checkpoint FIRST_ID SECOND_ID --vault VAULT', shared)
        self.assertIn("`lint-fix`", shared)

    def test_names_from_the_vault_stay_out_of_commands(self) -> None:
        for path in sorted((ROOT / "skills").glob("*/SKILL.md")):
            text = path.read_text(encoding="utf-8")
            if re.search(r"SHA-256 (?:preconditions|for each)|expected SHA-256|wiki-mode\.py|\$NOTE\b", text):
                self.assertIn(
                    "operation-transactions.md#names-in-commands", text, path.parent.name)

        shared = (ROOT / "skills/wiki/references/operation-transactions.md").read_text(encoding="utf-8")
        section = shared.split("## Names in commands", 1)[1].split("\n## ", 1)[0]
        blocks = re.findall(r"```bash\n(.*?)```", section, re.S)
        self.assertEqual(2, len(blocks))
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            vault, name = base / "vault", "Pump $(touch canary) `touch canary`.md"
            for folder in (".obsidian", ".raw", "wiki", "inbox"):
                (vault / folder).mkdir(parents=True)
            for folder in ("wiki", "inbox"):
                (vault / folder / name).write_bytes(b"text\n")
            (base / "path.txt").write_bytes(f"inbox/{name}\n".encode())
            (base / "bundle.json").write_text(json.dumps({
                "expected_hashes": {f"wiki/{name}": None, "wiki/New $(touch canary).md": None},
                "writes": [],
            }), encoding="utf-8")
            environment = {
                **os.environ, "VAULT": str(vault), "PATH_FILE": str(base / "path.txt"),
                "BUNDLE": str(base / "bundle.json"),
                "CORE": str(ROOT / "scripts/claude-obsidian.py"),
            }
            digest = hashlib.sha256(b"text\n").hexdigest()
            bash = find_bash()
            self.assertIsNotNone(bash, "no bash found; on Windows it comes with Git")
            if os.name == "nt" and not shutil.which("python3"):
                blocks = [block.replace("python3 ", "python ") for block in blocks]
            planned, hashes = (
                subprocess.run([bash, "-c", block], cwd=base, env=environment,
                               capture_output=True, text=True, timeout=60)
                for block in blocks
            )
            self.assertEqual(0, planned.returncode, planned.stdout + planned.stderr)
            self.assertIn(digest, planned.stdout)
            self.assertEqual(0, hashes.returncode, hashes.stdout + hashes.stderr)
            self.assertEqual(
                {f"wiki/{name}": digest, "wiki/New $(touch canary).md": None},
                json.loads(hashes.stdout))
            self.assertEqual([], list(base.rglob("canary")))

    def test_plan_hash_is_never_called_the_approval(self) -> None:
        for name in self.WRITERS:
            self.assertIn(
                "The hash proves only that the plan is unchanged. Approval is the user's answer",
                self._skill(name), name)

    def test_product_root_works_in_claude_code_and_other_hosts(self) -> None:
        for name in (*self.WRITERS, "wiki-query"):
            text = self._skill(name)
            self.assertIn('PRODUCT_ROOT="${CLAUDE_PLUGIN_ROOT}"', text, name)
            self.assertIn("/absolute/path/to/installed/claude-obsidian", text, name)
            self.assertIn(f"`skills/{name}` inside it", text, name)

    def test_delegation_has_a_limit_and_a_re_check(self) -> None:
        for name in self.WRITERS:
            text = self._skill(name)
            self.assertRegex(text, r"[Aa]t most four", name)
            self.assertIn("re-check", text, name)
        shared = (ROOT / "skills/wiki/references/operation-transactions.md").read_text(encoding="utf-8")
        for part in ("the goal", "the limits", "what counts as done", "the return format"):
            self.assertIn(part, shared.split("## Delegation", 1)[1], part)

    def test_setup_ends_with_doctor_and_filing_mode_names_the_router(self) -> None:
        self.assertIn('python3 "$CORE" doctor --vault', self._skill("wiki"))
        for name, kind in (("save", "concept"), ("wiki-ingest", "source"), ("autoresearch", "research")):
            self.assertIn(
                f'scripts/wiki-mode.py" --vault "$VAULT" route {kind} --name-file "$NAME_FILE"',
                self._skill(name), name)

    def test_fold_suffix_command_separates_batches_with_equal_dates(self) -> None:
        skill = (ROOT / "skills/wiki-fold/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("fold-k{K}-from-{EARLIEST-DATE}-to-{LATEST-DATE}-n{COUNT}\n", skill)
        code = re.search(r"python3 -I -c '([^']+)' \"\$HEADINGS_FILE\"", skill)
        self.assertIsNotNone(code)
        with tempfile.TemporaryDirectory() as directory:
            headings = Path(directory) / "headings.txt"
            results = []
            for text in ("## [2026-11-20] save | A", "## [2026-11-20] save | A\n",
                         "## [2026-11-20] save | B\n"):
                headings.write_text(text, encoding="utf-8")
                results.append(subprocess.run(
                    [sys.executable, "-c", code.group(1), str(headings)],
                    capture_output=True, text=True, check=True, timeout=30).stdout.strip())
        self.assertRegex(results[0], r"^[0-9a-f]{8}$")
        self.assertEqual(results[0], results[1])
        self.assertNotEqual(results[0], results[2])

    def test_dated_outside_facts_replaced_the_stale_ones(self) -> None:
        references = ROOT / "skills/wiki/references"
        css = (references / "css-snippets.md").read_text(encoding="utf-8")
        self.assertNotRegex(css, r"--callout-color:\s*\d")
        self.assertEqual(4, len(re.findall(r"--callout-color: rgb\(", css)))
        self.assertIn("1.13", css)
        guidance = (references / "model-guidance.md").read_text(encoding="utf-8")
        self.assertNotRegex(guidance, r"(?i)opus|argon|flash")
        for name in ("rest-api.md", "mcp-setup.md"):
            self.assertIn("5.6.0", (references / name).read_text(encoding="utf-8"), name)
        for relative in ("skills/wiki/references/coordination.md", "docs/multiple-devices.md"):
            text = " ".join((ROOT / relative).read_text(encoding="utf-8").split())
            for needle in ("One machine writes at a time", "`.raw/`", "doctor",
                           "Sync all other types", "ob sync --continuous", "mirror-remote"):
                self.assertIn(needle, text, relative)

    def test_haiku_4_5_is_described_as_the_deprecations_page_does(self) -> None:
        # Active, not guaranteed after 2026-10-15, no retirement announced (2026-12-22).
        for name in ("CHANGELOG.md", "docs/prefix-providers.md", "scripts/contextual-prefix.py"):
            text = " ".join((ROOT / name).read_text(encoding="utf-8").split())
            self.assertNotRegex(text, r"retired? (?:it )?at any time", name)

    def test_ledger_example_and_note_ids_pass_the_engine(self) -> None:
        text = (ROOT / "skills/wiki/references/provenance.md").read_text(encoding="utf-8")
        sources, claims = (json.loads(block) for block in re.findall(r"```json\n(.*?)```", text, re.S))
        day = date(2026, 12, 22)
        self.assertEqual([], validate_source_ledger(sources, as_of=day))
        self.assertEqual([], validate_claim_ledger(claims, sources, as_of=day))
        note = (ROOT / "skills/wiki/references/frontmatter.md").read_text(encoding="utf-8")
        self.assertIn(f"claim_ids:\n  - {next(iter(claims['claims']))}\n", note)

    def test_writers_state_the_catalog_link_and_log_heading(self) -> None:
        for name, kind in (("save", "save"), ("wiki-ingest", "ingest")):
            text = self._skill(name)
            self.assertIn("`[[wiki/questions/Title|Title]]`", text, name)
            heading = re.search(rf"`(## \[YYYY-MM-DD\] {kind} \| Title)`", text)
            self.assertIsNotNone(heading, name)
            self.assertRegex(heading.group(1).replace("YYYY-MM-DD", "2026-12-22"), workflow._LOG)

    def test_reminder_covers_prices_retirement_and_ollama(self) -> None:
        manifest = json.loads((ROOT / "config/upstream-references.json").read_text(encoding="utf-8"))
        pinned = {source["url"] for source in manifest["primary_web_sources"]}
        used = set()
        for name in ("docs/prefix-providers.md", "scripts/contextual-prefix.py", "scripts/tiling-check.py",
                     "skills/wiki-retrieve/references/reranker-models.md"):
            text = (ROOT / name).read_text(encoding="utf-8")
            used |= set(re.findall(r"https://(?:platform\.claude|docs\.ollama|ollama)\.com/[\w./-]*[\w-]", text))
        self.assertGreater(len(used), 6)
        self.assertEqual(set(), used - pinned)

    def test_security_policy_names_the_fallback_and_the_shared_sessions(self) -> None:
        text = " ".join((ROOT / "SECURITY.md").read_text(encoding="utf-8").split())
        self.assertIn('"security contact request" and nothing else', text)
        self.assertIn("## Approval gate", text)
        section = text.split("## Where one session reads hostile text", 1)[1].split("## ", 1)[0]
        for name in ("wiki-ingest", "autoresearch", "source-reader", "verifier"):
            self.assertIn(f"`{name}`", section)

    def test_doctor_reports_a_copy_that_lost_the_hidden_folders(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            copy = Path(directory) / "copy"
            shutil.copytree(ROOT / "templates/vault/wiki", copy / "wiki")
            shutil.copytree(ROOT / "templates/vault/.obsidian", copy / ".obsidian")
            result = subprocess.run(
                [sys.executable, str(ROOT / "scripts/claude-obsidian.py"),
                 "doctor", "--vault", str(copy)],
                capture_output=True, text=True, check=False, timeout=60)
            report = json.loads(result.stdout)
            self.assertEqual(
                (1, False, False, True),
                (result.returncode, report["checks"]["raw"], report["ok"], report["legacy_layout"]))


LEDGERS = ("wiki/meta/ledgers/source-ledger.json", "wiki/meta/ledgers/claim-ledger.json")


def _page(title: str, status: str, body: str) -> str:
    return (
        f"---\ntype: concept\ntitle: {title}\nstatus: {status}\ncreated: 2026-07-11\n"
        f"updated: 2026-07-11\ntags:\n  - knowledge\n---\n\n# {title}\n\n{body}\n"
    )


@unittest.skipIf(os.name == "nt", "transactions need a POSIX host")
class ConsolidationRecipeTests(unittest.TestCase):
    """The merge recipe in knowledge-recipes.md must pass the gate it names."""

    STAMP = "2026-07-11T00:00:00Z"

    def _bundle(self, vault: Path, operation: str, kind: str, writes: dict[str, str]) -> dict:
        def digest(relative: str) -> str | None:
            path = vault / relative
            return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None

        expected = {relative: digest(relative) for relative in writes}
        return {
            "schema": BUNDLE_SCHEMA,
            "operation_id": operation,
            "operation_type": kind,
            "expected_hashes": expected,
            "writes": [
                {
                    "path": relative,
                    "mode": "create" if expected[relative] is None else "replace",
                    "content": content,
                }
                for relative, content in writes.items()
            ],
        }

    def _coupled(self, vault: Path, kind: str, title: str, links: list[str]) -> dict[str, str]:
        index = (vault / "wiki/index.md").read_text(encoding="utf-8")
        log = (vault / "wiki/log.md").read_text(encoding="utf-8")
        listing = "".join(f"- [[{link}]]\n" for link in links if f"[[{link}]]" not in index)
        entry = f"## [2026-07-11] {kind} | {title}\n\n{title}.\n\n"
        head, mark, rest = log.partition("## [")
        return {
            "wiki/index.md": index.rstrip("\n") + "\n" + listing,
            "wiki/log.md": (head.rstrip("\n") + "\n\n" + entry + mark + rest).rstrip("\n") + "\n",
            "wiki/hot.md": (vault / "wiki/hot.md").read_text(encoding="utf-8"),
        }

    def _vault(self, parent: Path, with_ledgers: bool) -> Path:
        vault = parent / "vault"
        vault.mkdir()
        apply_bundle(vault, build_vault_bundle(
            vault, operation_id="init", operation_type="setup",
            generated_at=self.STAMP, adopt=False,
        ))
        writes = {
            "wiki/concepts/Alpha.md": _page("Alpha", "developing", "Alpha fact."),
            "wiki/concepts/Beta.md": _page("Beta", "developing", "Beta fact."),
        }
        if with_ledgers:
            writes.update(self._ledgers("wiki/concepts/Beta.md", "Beta"))
        writes.update(self._coupled(vault, "save", "Two notes", ["concepts/Alpha", "concepts/Beta"]))
        apply_bundle(vault, self._bundle(vault, "seed", "save", writes))
        return vault

    def _ledgers(self, page: str, anchor: str) -> dict[str, str]:
        source_id = stable_source_id("url", "https://example.com/beta", None)
        source = {
            "origin": {"kind": "url", "locator": "https://example.com/beta"},
            "content_kind": "webpage", "title": "Beta source", "authority": "official",
            "content_sha256": None, "ingested_at": None, "retrieved_at": "2026-07-01",
            "refresh_due": "2036-01-01", "review_status": "active",
            "independence_key": "example", "pages": [page], "supersedes": None,
        }
        claim = {
            "text": "Beta fact.", "location": {"path": page, "anchor": anchor},
            "risk": "normal", "assessment": "accepted", "confidence": "medium",
            "evidence": [{"source_id": source_id, "relation": "supports", "locator": None}],
            "reviewed_at": "2026-07-11", "supersedes": None, "notes": None,
        }
        documents = (
            {"schema": SOURCE_SCHEMA, "generated_at": self.STAMP, "sources": {source_id: source}},
            {"schema": CLAIM_SCHEMA, "generated_at": self.STAMP, "claims": {"clm-beta": claim}},
        )
        return {path: json.dumps(value) + "\n" for path, value in zip(LEDGERS, documents)}

    def _merge(self, vault: Path, kind: str, with_ledgers: bool) -> dict:
        writes = {
            "wiki/concepts/Alpha.md": _page(
                "Alpha", "developing", "Alpha fact.\n\n## Beta\n\nBeta fact."),
            "wiki/concepts/Beta.md": _page(
                "Beta", "superseded", "Merged into [[concepts/Alpha|Alpha]]: same subject."),
        }
        if with_ledgers:
            writes.update(self._ledgers("wiki/concepts/Alpha.md", "Beta"))
        writes.update(self._coupled(vault, kind, "Merge Beta into Alpha", []))
        return self._bundle(vault, f"merge-{kind}", kind, writes)

    def test_documented_type_merges_notes_with_and_without_ledger_records(self) -> None:
        recipe = (ROOT / "skills/wiki/references/knowledge-recipes.md").read_text(encoding="utf-8")
        merge = " ".join(recipe.split("## Consolidate overlapping notes", 1)[1].split())
        named = re.findall(r"`operation_type: ([a-z-]+)` workflow bundle", merge)
        self.assertEqual(1, len(named), named)
        self.assertIn("still need their link in the catalog", merge)
        for with_ledgers in (False, True):
            with self.subTest(with_ledgers=with_ledgers), tempfile.TemporaryDirectory() as directory:
                vault = self._vault(Path(directory), with_ledgers)
                bundle = self._merge(vault, named[0], with_ledgers)
                report = inspect_workflow(vault, bundle)
                self.assertEqual([], report["workflow_findings"])
                apply_workflow(vault, bundle, approved_plan_sha256=report["approval_sha256"])
                self.assertIn("Beta fact.", (vault / "wiki/concepts/Alpha.md").read_text())
                self.assertIn("superseded", (vault / "wiki/concepts/Beta.md").read_text())
                lint = lint_vault(vault, as_of=date(2026, 7, 12))
                self.assertEqual(0, lint["summary"]["issues_found"], lint)

    def test_ingest_type_still_refuses_a_merge_without_a_source(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            vault = self._vault(Path(directory), False)
            report = inspect_workflow(vault, self._merge(vault, "ingest", False))
            codes = {finding["code"] for finding in report["workflow_findings"]}
            self.assertEqual({"MISSING_PROVENANCE_WRITE", "MISSING_INGEST_SOURCE"}, codes)


if __name__ == "__main__":
    unittest.main()
