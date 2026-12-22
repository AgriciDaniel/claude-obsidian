#!/usr/bin/env python3
"""Static contracts for skill routing, trust, and methodology templates."""

from __future__ import annotations

import json
import re
import shutil
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from claude_obsidian import __version__
from claude_obsidian.lint_engine import lint_vault
from claude_obsidian.page_schema import PAGE_TYPES
from claude_obsidian.transaction import BUNDLE_SCHEMA, inspect_bundle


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
            {"Write", "Edit", "WebFetch", "WebSearch"}.issubset(verifier_disallowed_set),
            verifier_disallowed_set,
        )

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


if __name__ == "__main__":
    unittest.main()
