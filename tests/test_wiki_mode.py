#!/usr/bin/env python3
"""test_wiki_mode.py: hermetic tests for scripts/wiki-mode.py.

Covers config load/save round-trip, all 4 modes' routing, slugification, ID
minting, and the default-to-generic fallback when .vault-meta/mode.json is
absent. No network, no LLM, no ollama. Pure stdlib + subprocess.

Usage:
  python3 tests/test_wiki_mode.py
"""

import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parent.parent
HELPER = ROOT / "scripts" / "wiki-mode.py"

spec = importlib.util.spec_from_file_location("wiki_mode", HELPER)
wm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wm)


class Fail(SystemExit):
    pass


def assert_eq(label, expected, actual):
    if expected != actual:
        raise Fail(f"FAIL {label}: expected {expected!r}, got {actual!r}")
    print(f"OK   {label}")


def assert_true(label, cond, hint=""):
    if not cond:
        raise Fail(f"FAIL {label}{(': ' + hint) if hint else ''}")
    print(f"OK   {label}")


# ─── Default-to-generic when no config file ──────────────────────────────────
def test_load_config_defaults_to_generic_when_absent():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            mock.patch.object(wm, "VAULT_ROOT", root),
            mock.patch.object(wm, "MODE_PATH", root / ".vault-meta/mode.json"),
        ):
            cfg = wm.load_config()
            assert_eq("absent config → mode=generic", "generic", cfg["mode"])
            assert_eq("schema_version present", 1, cfg["schema_version"])
            assert_true(
                "all 4 mode configs present",
                set(cfg["config"].keys()) == {"lyt", "para", "zettelkasten", "generic"},
            )


# ─── Existing config load ────────────────────────────────────────────────────
def test_load_existing_config():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        mode_path = root / ".vault-meta/mode.json"
        mode_path.parent.mkdir()
        mode_path.write_text(
            json.dumps(
                {
                    "mode": "lyt",
                    "configured_at": "2026-05-17T00:00:00Z",
                    "config": {"zettelkasten": {"id_format": "YYYYMMDDHHMMSSffffff"}},
                }
            ),
            encoding="utf-8",
        )
        with (
            mock.patch.object(wm, "VAULT_ROOT", root),
            mock.patch.object(wm, "MODE_PATH", mode_path),
        ):
            cfg2 = wm.load_config()
            assert_eq("existing mode", "lyt", cfg2["mode"])
            assert_eq(
                "existing configured_at", "2026-05-17T00:00:00Z", cfg2["configured_at"]
            )
            assert_eq(
                "legacy zettel format reports the effective allocator",
                wm.ZETTEL_ID_FORMAT,
                cfg2["config"]["zettelkasten"]["id_format"],
            )


# ─── Existing corrupt mode.json fails closed ────────────────────────────────
def test_corrupted_config_fails_closed():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        mode_path = root / ".vault-meta/mode.json"
        mode_path.parent.mkdir()
        mode_path.write_text("{ this is not valid json", encoding="utf-8")
        with (
            mock.patch.object(wm, "VAULT_ROOT", root),
            mock.patch.object(wm, "MODE_PATH", mode_path),
        ):
            try:
                wm.load_config()
            except SystemExit as exc:
                assert_eq("corrupted config → exit 5", 5, exc.code)
            else:
                raise Fail("FAIL corrupt existing config must not select generic")


# ─── Mode=generic routing ──────────────────────────
def test_generic_routing():
    cfg = dict(wm.DEFAULT_CONFIG)
    cfg["mode"] = "generic"
    assert_eq(
        "generic source preserves spaces and case",
        "wiki/sources/Karpathy 2025 essay.md",
        wm.route_path("generic", "source", "Karpathy 2025 essay", cfg),
    )
    assert_eq(
        "generic entity preserves case",
        "wiki/entities/Andrej Karpathy.md",
        wm.route_path("generic", "entity", "Andrej Karpathy", cfg),
    )
    assert_eq(
        "generic concept",
        "wiki/concepts/Compounding Vault.md",
        wm.route_path("generic", "concept", "Compounding Vault", cfg),
    )
    assert_eq(
        "generic session",
        "wiki/sessions/v1-8-launch-prep.md",
        wm.route_path("generic", "session", "v1.8 launch prep", cfg),
    )
    assert_eq(
        "generic question preserves spaces and case",
        "wiki/questions/What is my ISPs CGNAT policy.md",
        wm.route_path("generic", "question", "What is my ISPs CGNAT policy", cfg),
    )


# ─── Mode=lyt routing: all atomic notes flat under wiki/notes/ ──────────────
def test_lyt_routing():
    cfg = dict(wm.DEFAULT_CONFIG)
    cfg["mode"] = "lyt"
    src = wm.route_path("lyt", "source", "Karpathy essay", cfg)
    ent = wm.route_path("lyt", "entity", "Andrej Karpathy", cfg)
    con = wm.route_path("lyt", "concept", "Compounding Vault", cfg)
    assert_true("lyt source goes to notes/", src.startswith("wiki/notes/"), hint=src)
    assert_true("lyt entity goes to notes/", ent.startswith("wiki/notes/"), hint=ent)
    assert_true("lyt concept goes to notes/", con.startswith("wiki/notes/"), hint=con)


# ─── Mode=para routing: actionability-based folders ─────────────────────────
def test_para_routing():
    cfg = dict(wm.DEFAULT_CONFIG)
    cfg["mode"] = "para"
    src = wm.route_path("para", "source", "Karpathy essay", cfg)
    ent = wm.route_path("para", "entity", "Andrej Karpathy", cfg)
    sess = wm.route_path("para", "session", "v1.8 prep", cfg)
    res = wm.route_path("para", "research", "compounding-vault", cfg)
    assert_true(
        "para source → resources/incoming/",
        src.startswith("wiki/resources/incoming/"),
        hint=src,
    )
    assert_true(
        "para entity → resources/people/",
        ent.startswith("wiki/resources/people/"),
        hint=ent,
    )
    assert_true(
        "para session → projects/inbox/",
        sess.startswith("wiki/projects/inbox/"),
        hint=sess,
    )
    assert_true(
        "para research → resources/<topic>/",
        "wiki/resources/compounding-vault/" in res,
        hint=res,
    )


# ─── Mode=zettelkasten routing: flat, timestamp-prefixed ────────────────────
def test_zettelkasten_routing():
    cfg = dict(wm.DEFAULT_CONFIG)
    cfg["mode"] = "zettelkasten"
    p = wm.route_path("zettelkasten", "source", "Karpathy essay", cfg)
    # Format: wiki/<20-digit-UTC-timestamp>-<UUIDv4-hex>-<slug>.md
    assert_true("zettel path starts with wiki/", p.startswith("wiki/"), hint=p)
    assert_true("zettel no subfolders", p.count("/") == 1, hint=p)
    fname = p.rsplit("/", 1)[1]
    assert_true(
        "zettel ID has timestamp and UUIDv4 nonce",
        re.fullmatch(r"\d{20}-[0-9a-f]{32}-Karpathy-essay\.md", fname) is not None,
        hint=fname,
    )


# ─── Zettel ID format ───────────────────────────────────────────────────────
def test_mint_zettel_id_format():
    zid = wm.mint_zettel_id()
    assert_true(
        "zettel ID is timestamp plus UUIDv4 hex",
        re.fullmatch(r"\d{20}-[0-9a-f]{32}", zid) is not None,
        hint=zid,
    )


def test_mint_zettel_id_collision_resistance():
    """A repeated wall-clock value must not make batch allocation flaky."""
    fixed = datetime(2026, 7, 11, 12, 34, 56, 123456, tzinfo=timezone.utc)

    class FrozenDateTime:
        @classmethod
        def now(cls, tz=None):
            assert tz is timezone.utc
            return fixed

    with mock.patch.object(wm, "datetime", FrozenDateTime):
        ids = [wm.mint_zettel_id() for _ in range(10_000)]

    assert_eq("zettel IDs all distinct with a frozen clock", 10_000, len(set(ids)))
    assert_true(
        "frozen-clock IDs retain one sortable timestamp prefix",
        all(value.startswith("20260711123456123456-") for value in ids),
    )


def test_slugify_extended_unicode():
    """v1.8.1 fix: explicit test coverage for CJK + Cyrillic (verifier LOW).
    The slugify function preserves any Unicode word character; only ASCII
    punctuation and emoji get stripped/converted.
    """
    assert_eq("CJK preserved", "日本語の文書", wm.slugify("日本語の文書"))
    assert_eq("Cyrillic with space", "Привет-мир", wm.slugify("Привет мир"))
    assert_eq("Mixed scripts", "Hello-мир-café", wm.slugify("Hello мир café"))
    # Emoji is stripped (not in \w); surrounding text joined by single hyphen
    assert_eq(
        "Emoji becomes single hyphen between words",
        "Test-emoji",
        wm.slugify("Test 🎉 emoji"),
    )


# ─── Slugify handles unicode + special chars ────────────────────────────────
def test_slugify():
    # Case is PRESERVED to match v1.7 entity/concept filing conventions.
    assert_eq("ascii slug", "Karpathy-2025-essay", wm.slugify("Karpathy 2025 essay"))
    assert_eq("unicode preserved", "café-résumé", wm.slugify("café résumé"))
    # Periods become hyphens (so v1.7 → v1-7, not v17)
    assert_eq(
        "dots become hyphens", "v1-7-launch-prep", wm.slugify("v1.7 launch! prep?")
    )
    assert_eq("empty → 'untitled'", "untitled", wm.slugify(""))


def test_routes_bound_portable_component_bytes():
    """Long ASCII and Unicode names must remain usable filesystem leaves."""
    generic = dict(wm.DEFAULT_CONFIG)
    generic["mode"] = "generic"
    zettel = dict(wm.DEFAULT_CONFIG)
    zettel["mode"] = "zettelkasten"

    ascii_a = "a" * 1_000
    ascii_b = "a" * 999 + "b"
    generic_a = wm.route_path("generic", "concept", ascii_a, generic)
    generic_b = wm.route_path("generic", "concept", ascii_b, generic)
    zettel_path = wm.route_path("zettelkasten", "source", ascii_a, zettel)
    unicode_path = wm.route_path("generic", "entity", "界" * 1_000, generic)

    paths = (generic_a, generic_b, zettel_path, unicode_path)
    leaves = [path.rsplit("/", 1)[1] for path in paths]
    byte_lengths = [len(leaf.encode("utf-8")) for leaf in leaves]
    assert_true(
        "all routed leaves fit the 255-byte portability floor",
        all(length <= 255 for length in byte_lengths),
        hint=repr(byte_lengths),
    )
    assert_true(
        "long same-prefix names retain distinct hash suffixes", generic_a != generic_b
    )
    assert_true(
        "long routes retain Markdown suffixes",
        all(leaf.endswith(".md") for leaf in leaves),
    )
    reserved_names = (
        "CON",
        "CON.txt",
        "prn.log",
        "AUX.any",
        "nul.data",
        "COM1.txt",
        "LPT9.log",
        "COM¹.txt",
        "LPT³.log",
    )
    reserved_paths = [
        wm.route_path("generic", "concept", name, generic) for name in reserved_names
    ]
    assert_true(
        "Windows reserved device stems and extensions are made portable",
        all(path.rsplit("/", 1)[1].startswith("_") for path in reserved_paths),
        hint=repr(reserved_paths),
    )
    assert_eq(
        "without its $ this is no device name", "wiki/concepts/CONIN.txt.md",
        wm.route_path("generic", "concept", "CONIN$.txt", generic),
    )


# ─── Path-traversal hardening (v1.8.2): entity/concept names cannot escape ──
def test_safe_name_strips_path_separators():
    """v1.8.2 fix: names that intentionally preserve case (entity, concept)
    must not allow path traversal via '../', leading '/', backslashes, NULs,
    or control characters. Spaces and case are still preserved.
    """
    assert_eq(
        "traversal '../' stripped", "etcpasswd", wm.safe_name("../../../etc/passwd")
    )
    assert_eq("leading '/' stripped", "etcpasswd", wm.safe_name("/etc/passwd"))
    assert_eq("backslash stripped", "etcpasswd", wm.safe_name("..\\..\\etc\\passwd"))
    assert_eq("NUL stripped", "foobar", wm.safe_name("foo\x00bar"))
    assert_eq("control chars stripped", "foobar", wm.safe_name("foo\x01\x02bar"))
    assert_eq(
        "leading dot stripped (no hidden files)", "hidden", wm.safe_name(".hidden")
    )
    assert_eq(
        "leading hyphen stripped (no flag escapes)", "flag", wm.safe_name("-flag")
    )
    assert_eq(
        "spaces + case preserved", "Andrej Karpathy", wm.safe_name("Andrej Karpathy")
    )
    assert_eq("empty after strip → 'untitled'", "untitled", wm.safe_name("/"))


def test_safe_name_strips_obsidian_link_syntax():
    """A filename holding #, ^, [ or ] cannot be a wikilink target."""
    assert_eq("hash stripped", "C in Depth", wm.safe_name("C# in Depth"))
    assert_eq(
        "brackets and hash stripped", "Issue 42 draft", wm.safe_name("Issue #42 [draft]")
    )
    assert_eq("caret stripped", "ab", wm.safe_name("a^b"))


def test_routed_path_runs_nothing_in_a_shell():
    """Every page type and mode, typed into each kind of shell quoting."""
    title = "Pump $(touch canary) `touch canary` ${IFS} it's; touch canary & (x)"
    cfg = wm.default_config()
    with tempfile.TemporaryDirectory() as tmp:
        for mode in wm.VALID_MODES:
            for kind in wm.VALID_TYPES:
                path = wm.route_path(mode, kind, title, cfg)
                assert_true(f"{mode} {kind}: no shell characters", not set(path) & set("$`;&'()"))
                for quoted in (f'"{path}"', f"'{path}'"):
                    subprocess.run(["bash", "-c", f"printf %s {quoted}"], cwd=tmp,
                                   capture_output=True, timeout=10, check=True)
        assert_eq("nothing ran", [], list(Path(tmp).iterdir()))


def test_route_mentions_a_page_filed_under_its_older_name():
    with tempfile.TemporaryDirectory() as tmp:
        vault = Path(tmp)
        (vault / "wiki/concepts").mkdir(parents=True)
        (vault / "wiki/concepts/Q&A (new).md").write_text("x", encoding="utf-8")
        for name, expected in (("Q&A (new)", True), ("Other (new)", False)):
            run = subprocess.run(
                [sys.executable, str(HELPER), "--vault", str(vault), "route", "concept", name],
                capture_output=True, text=True, timeout=10,
            )
            assert_eq(f"{name}: routed", 0, run.returncode)
            assert_eq(f"{name}: older page is mentioned", expected, "older file name" in run.stderr)
            assert_true(f"{name}: the older name is not printed", "(new)" not in run.stdout + run.stderr)


def test_generic_source_and_question_reuse_legacy_slug_pages():
    """Re-filing a title routed before 3.0.0 must not create a duplicate page."""
    cfg = wm.default_config()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "wiki/sources").mkdir(parents=True)
        (root / "wiki/sources/Attention-Is-All-You-Need.md").write_text("x", encoding="utf-8")
        with mock.patch.object(wm, "VAULT_ROOT", root):
            assert_eq(
                "existing slug source is reused",
                "wiki/sources/Attention-Is-All-You-Need.md",
                wm.route_path("generic", "source", "Attention Is All You Need", cfg),
            )
            assert_eq(
                "new question keeps its title",
                "wiki/questions/Attention Is All You Need.md",
                wm.route_path("generic", "question", "Attention Is All You Need", cfg),
            )
            (root / "wiki/sources/Attention Is All You Need.md").write_text("y", encoding="utf-8")
            assert_eq(
                "title page wins once it exists",
                "wiki/sources/Attention Is All You Need.md",
                wm.route_path("generic", "source", "Attention Is All You Need", cfg),
            )


def test_route_path_blocks_traversal_for_generic_entity_and_concept():
    """The end-to-end route must not allow the returned path to escape vault root."""
    import os

    cfg = dict(wm.DEFAULT_CONFIG)
    cfg["mode"] = "generic"
    vault = os.path.abspath(".")
    for content_type, malicious in [
        ("entity", "../../../etc/passwd"),
        ("concept", "/etc/passwd"),
        ("entity", "..\\..\\..\\Windows\\System32"),
        ("research", "../escape"),
    ]:
        p = wm.route_path("generic", content_type, malicious, cfg)
        abs_p = os.path.abspath(p)
        assert_true(
            f"generic {content_type}({malicious!r}) stays inside vault",
            abs_p.startswith(vault + os.sep),
            hint=f"got {abs_p}",
        )


def test_route_path_blocks_traversal_for_para_entity_and_concept():
    import os

    cfg = dict(wm.DEFAULT_CONFIG)
    cfg["mode"] = "para"
    vault = os.path.abspath(".")
    for content_type, malicious in [
        ("entity", "../../../etc/passwd"),
        ("concept", "/etc/shadow"),
    ]:
        p = wm.route_path("para", content_type, malicious, cfg)
        abs_p = os.path.abspath(p)
        assert_true(
            f"para {content_type}({malicious!r}) stays inside vault",
            abs_p.startswith(vault + os.sep),
            hint=f"got {abs_p}",
        )


def test_mode_folder_overrides_and_final_routes_are_confined_to_wiki():
    unsafe_folders = (
        "../../outside/",
        "/absolute/",
        "wiki/../outside/",
        "wiki\\outside/",
        "wiki//outside/",
        "wiki/outside",
    )
    for folder in unsafe_folders:
        cfg = wm.default_config()
        cfg["config"]["generic"]["entities_folder"] = folder
        try:
            wm.validate_mode_folders(cfg)
        except ValueError:
            pass
        else:
            raise Fail(f"FAIL unsafe mode folder accepted: {folder!r}")
        if folder.endswith("/"):
            try:
                wm.route_path("generic", "entity", "Escaped", cfg)
            except ValueError:
                pass
            else:
                raise Fail(f"FAIL unsafe final route accepted: {folder!r}")
    print("OK   unsafe mode folders and final routes rejected")


# ─── CLI --mode preview override (v1.8.2) ───────────────────────────────────
def test_cli_route_mode_override_previews_without_writing():
    """`route --mode lyt source X` must return an lyt path even when current
    mode is generic, and must NOT modify .vault-meta/mode.json."""
    with tempfile.TemporaryDirectory() as directory:
        vault = Path(directory)
        (vault / "wiki").mkdir()
        (vault / ".raw").mkdir()
        before = subprocess.run(
            [sys.executable, str(HELPER), "--vault", str(vault), "get"],
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout.strip()
        result = subprocess.run(
            [
                sys.executable,
                str(HELPER),
                "--vault",
                str(vault),
                "route",
                "--mode",
                "lyt",
                "source",
                "Preview Test",
            ],
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert_eq("cli route --mode rc=0", 0, result.returncode)
        path = result.stdout.strip()
        assert_true(
            "preview returns lyt notes/ path", path.startswith("wiki/notes/"), hint=path
        )
        after = subprocess.run(
            [sys.executable, str(HELPER), "--vault", str(vault), "get"],
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout.strip()
        assert_eq("current mode unchanged by preview", before, after)


def test_cli_route_emits_utf8_under_a_legacy_console_encoding():
    with tempfile.TemporaryDirectory() as directory:
        vault = Path(directory)
        (vault / "wiki").mkdir()
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONIOENCODING"] = "cp1252"
        result = subprocess.run(
            [sys.executable, str(HELPER), "--vault", str(vault), "route", "concept", "Café ıstanbul"],
            env=env,
            capture_output=True,
            timeout=5,
        )
        stderr = result.stderr.decode("utf-8", "replace")
        assert_eq("cp1252 route rc=0", 0, result.returncode)
        assert_true(
            "cp1252 route has no traceback", "UnicodeEncodeError" not in stderr, hint=stderr[-500:]
        )
        path = result.stdout.decode("utf-8").strip()
        assert_true("cp1252 route keeps non-cp1252 name", "ıstanbul" in path, hint=path)


def test_cli_route_mode_override_rejects_invalid():
    with tempfile.TemporaryDirectory() as directory:
        vault = Path(directory)
        (vault / "wiki").mkdir()
        result = subprocess.run(
            [
                sys.executable,
                str(HELPER),
                "--vault",
                str(vault),
                "route",
                "--mode",
                "bogus",
                "source",
                "X",
            ],
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert_true(
            "preview rejects bogus mode",
            result.returncode != 0,
            hint=f"rc={result.returncode}",
        )


# ─── Invalid content type raises ───────────────────────────────────────────
def test_invalid_content_type_raises():
    cfg = dict(wm.DEFAULT_CONFIG)
    try:
        wm.route_path("generic", "garbage", "x", cfg)
        raise Fail("expected SystemExit(4) for invalid type")
    except SystemExit as e:
        assert_eq("invalid type → exit 4", 4, e.code)


# ─── CLI subprocess: `wiki-mode.py get` returns mode string ─────────────────
def test_cli_get_returns_mode():
    """End-to-end CLI test via subprocess; uses the actual vault's mode (or generic if absent)."""
    with tempfile.TemporaryDirectory() as directory:
        vault = Path(directory)
        (vault / "wiki").mkdir()
        result = subprocess.run(
            [sys.executable, str(HELPER), "--vault", str(vault), "get"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert_eq("cli get rc=0", 0, result.returncode)
        mode = result.stdout.strip()
        assert_true(
            "cli get returns one of 4 modes",
            mode in ("generic", "lyt", "para", "zettelkasten"),
            hint=mode,
        )


def test_cli_get_rejects_existing_corrupt_config():
    with tempfile.TemporaryDirectory() as directory:
        vault = Path(directory)
        (vault / "wiki").mkdir()
        mode_path = vault / ".vault-meta/mode.json"
        mode_path.parent.mkdir()
        mode_path.write_text("{invalid", encoding="utf-8")
        result = subprocess.run(
            [sys.executable, str(HELPER), "--vault", str(vault), "get"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert_eq("cli corrupt config rc=5", 5, result.returncode)
        assert_eq("cli corrupt config emits no mode", "", result.stdout.strip())
        assert_true(
            "cli corrupt config explains fail-closed behavior",
            "repair it before routing" in result.stderr,
            hint=result.stderr,
        )


# ─── CLI subprocess: `wiki-mode.py id` returns a sortable nonce ID ───────
def test_cli_id_returns_timestamp():
    with tempfile.TemporaryDirectory() as directory:
        vault = Path(directory)
        (vault / "wiki").mkdir()
        result = subprocess.run(
            [sys.executable, str(HELPER), "--vault", str(vault), "id"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert_eq("cli id rc=0", 0, result.returncode)
        zid = result.stdout.strip()
        assert_true(
            "cli id is timestamp plus UUIDv4 hex",
            re.fullmatch(r"\d{20}-[0-9a-f]{32}", zid) is not None,
            hint=zid,
        )


# ─── CLI subprocess: `wiki-mode.py route source NAME` returns a path ────────
def test_cli_route_returns_path():
    with tempfile.TemporaryDirectory() as directory:
        vault = Path(directory)
        (vault / "wiki").mkdir()
        result = subprocess.run(
            [
                sys.executable,
                str(HELPER),
                "--vault",
                str(vault),
                "route",
                "source",
                "Test Source",
            ],
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert_eq("cli route rc=0", 0, result.returncode)
        path = result.stdout.strip()
        assert_true(
            "cli route returns wiki-rooted path", path.startswith("wiki/"), hint=path
        )
        assert_true("cli route returns .md path", path.endswith(".md"), hint=path)


# ─── CLI subprocess: invalid mode rejected ──────────────────────────────────
def test_cli_set_is_unavailable():
    result = subprocess.run(
        [sys.executable, str(HELPER), "set", "bogus"],
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert_true(
        "legacy cli set is unavailable",
        result.returncode != 0,
        hint=f"rc={result.returncode}",
    )


# ─── CLI subprocess: templates listing returns all 6 ───────────────────────
def test_cli_templates_lists_six():
    with tempfile.TemporaryDirectory() as directory:
        vault = Path(directory)
        (vault / "wiki").mkdir()
        result = subprocess.run(
            [sys.executable, str(HELPER), "--vault", str(vault), "templates"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert_eq("cli templates rc=0", 0, result.returncode)
        lines = [line for line in result.stdout.strip().split("\n") if line]
        assert_eq("cli templates returns 6 paths", 6, len(lines))


# ─── Single-source page vocabulary (claude_obsidian.page_schema) ─────────────
def test_routable_types_are_derived_not_restated():
    """Regression: VALID_TYPES was a fifth hand-maintained copy of the vocabulary.

    Four sources declared `type` differently (WIKI.md, the frontmatter reference,
    the save skill, and this router), with a union of twelve values and an
    intersection of two. The router must now read the one declaration.
    """
    from claude_obsidian.page_schema import LEGACY_TYPE_ALIASES, ROUTABLE_TYPES

    assert_eq(
        "VALID_TYPES derives from page_schema",
        set(ROUTABLE_TYPES) | set(LEGACY_TYPE_ALIASES),
        set(wm.VALID_TYPES),
    )


def test_question_is_routable_in_every_mode():
    """Regression: `question` is documented in WIKI.md and the root layout ships
    wiki/questions/, yet the router rejected it, so the save skill's own default
    note kind had no filing destination."""
    cfg = wm.default_config()
    for mode in ("generic", "lyt", "para", "zettelkasten"):
        path = wm.route_path(mode, "question", "an open question", cfg)
        assert_true(
            f"question routes under {mode}",
            path.startswith("wiki/") and path.endswith(".md"),
            hint=path,
        )


def test_unroutable_valid_type_is_distinguished_from_unknown_type():
    """Regression: both cases exited 4 with no message, so a typo and a valid
    page type that has no filing destination were indistinguishable.

    The distinction must reach a SCRIPT, not only a human: the argument for this
    change is that the two are different problems with different fixes, and a
    caller branching on `$?` learns nothing from a message on stderr. Asserting
    only the text would have left the fix applied halfway.
    """
    from claude_obsidian.page_schema import (
        UNKNOWN_TYPE_EXIT,
        UNROUTABLE_TYPE_EXIT,
        route_rejection,
    )

    assert_true(
        "the two rejection exit codes are distinct",
        UNKNOWN_TYPE_EXIT != UNROUTABLE_TYPE_EXIT,
        hint=f"{UNKNOWN_TYPE_EXIT} vs {UNROUTABLE_TYPE_EXIT}",
    )

    for page_type in ("overview", "meta", "fold", "comparison"):
        rejection = route_rejection(page_type)
        assert_true(
            f"{page_type} is valid but not routable",
            rejection is not None and "valid page type" in rejection.message,
            hint=str(rejection),
        )
        assert_eq(
            f"{page_type} exits with the unroutable code",
            UNROUTABLE_TYPE_EXIT,
            rejection.exit_code,
        )

    unknown = route_rejection("garbage")
    assert_true(
        "unknown type says unknown",
        unknown is not None and "unknown type" in unknown.message,
        hint=str(unknown),
    )
    assert_eq("unknown type keeps exit 4", UNKNOWN_TYPE_EXIT, unknown.exit_code)


def test_route_rejection_exit_codes_reach_the_command_line():
    """The codes are only worth having if the CLI actually returns them."""
    with tempfile.TemporaryDirectory() as directory:
        vault = Path(directory)
        (vault / "wiki").mkdir()
        for page_type, expected in (("overview", 6), ("garbage", 4)):
            done = subprocess.run(
                [sys.executable, str(HELPER), "route", page_type, "x", "--vault", str(vault)],
                capture_output=True, text=True, timeout=10,
            )
            assert_eq(f"`route {page_type}` exit code", expected, done.returncode)


def test_routable_types_cannot_escape_the_page_vocabulary():
    """Regression the first version of this module shipped: PAGE_TYPES and
    ROUTABLE_TYPES were two hand-written tuples with nothing tying them together,
    so a routable type that was not a valid page type would have been cleared by
    `route_rejection` while the frontmatter vocabulary rejected it, the exact
    two-copies-drift this module exists to end, reintroduced one level up.

    ROUTABLE_TYPES is now subtraction, so ⊆ holds structurally. This covers the
    direction subtraction cannot: a typo in NON_ROUTABLE_TYPES silently leaves a
    type routable, and nothing else would notice.
    """
    from claude_obsidian.page_schema import (
        NON_ROUTABLE_TYPES,
        PAGE_TYPES,
        ROUTABLE_TYPES,
    )

    unknown = sorted(set(NON_ROUTABLE_TYPES) - set(PAGE_TYPES))
    assert_eq("every NON_ROUTABLE_TYPES value is a real page type", [], unknown)
    assert_eq(
        "routable and non-routable partition the vocabulary",
        sorted(PAGE_TYPES),
        sorted(set(ROUTABLE_TYPES) | set(NON_ROUTABLE_TYPES)),
    )


def test_legacy_research_alias_keeps_its_exact_destinations():
    """`research` was accepted by the CLI and documented nowhere. It stays
    accepted, and its paths must not move: rewriting it as an alias of `concept`
    would silently relocate para-mode research folders."""
    cfg = wm.default_config()
    assert_eq(
        "generic research destination unchanged",
        "wiki/concepts/x.md",
        wm.route_path("generic", "research", "x", cfg),
    )
    assert_eq(
        "para research destination unchanged",
        "wiki/resources/x/x.md",
        wm.route_path("para", "research", "x", cfg),
    )


def test_legacy_mode_json_on_disk_routes_through_both_callers():
    """Regression: `questions_folder` is a folder key added after release, so no
    existing `mode.json` contains it. Both callers own a separate default document
    and merge the on-disk file onto it, so this must be exercised on the REAL path
    (through a file on disk), not by deleting a key from an in-memory default,
    which is a state neither caller can reach.
    """
    with tempfile.TemporaryDirectory() as directory:
        vault = Path(directory)
        (vault / "wiki").mkdir()
        meta = vault / ".vault-meta"
        meta.mkdir()
        legacy = {
            "schema_version": 1,
            "mode": "generic",
            "configured_at": "2026-06-09T14:38:44Z",
            "config": {
                "generic": {
                    "sources_folder": "wiki/sources/",
                    "entities_folder": "wiki/entities/",
                    "concepts_folder": "wiki/concepts/",
                    "sessions_folder": "wiki/sessions/",
                }
            },
        }
        (meta / "mode.json").write_text(json.dumps(legacy), encoding="utf-8")

        routed = subprocess.run(
            [sys.executable, str(HELPER), "route", "question", "x", "--vault", str(vault)],
            capture_output=True, text=True, timeout=10,
        )
        assert_eq("legacy mode.json routes question", 0, routed.returncode)
        assert_eq(
            "legacy mode.json gets the default questions_folder",
            "wiki/questions/x.md",
            routed.stdout.strip(),
        )

        core = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "claude-obsidian.py"),
             "mode", "get", "--vault", str(vault)],
            capture_output=True, text=True, timeout=15,
        )
        assert_eq("legacy mode.json loads through the core CLI", 0, core.returncode)


def _documented_page_types() -> list[str]:
    """Page types read from WIKI.md's `| Type | Purpose |` TABLE.

    Anchored on the table header and stopping at the first non-row, because a
    whole-file substring search is not a check: the first version of this test
    asked whether ``f"`{page_type}`"`` appeared anywhere in WIKI.md, and the same
    commit added a paragraph naming five of the types in prose. Deleting the
    entire table would have left it green: it was satisfied by its own PR's
    wording rather than by the documentation it claimed to verify.
    """
    lines = (ROOT / "WIKI.md").read_text(encoding="utf-8").splitlines()
    try:
        start = lines.index("| Type | Purpose |")
    except ValueError:  # pragma: no cover - asserted by the caller
        return []
    found = []
    for line in lines[start + 2 :]:  # skip the header and its `|---|---|`
        if not line.startswith("|"):
            break
        cell = line.split("|")[1].strip()
        if cell.startswith("`") and cell.endswith("`"):
            found.append(cell.strip("`"))
    return found


def test_page_vocabulary_matches_the_documented_table():
    """Anti-drift, in BOTH directions.

    One declaration only pays off if the doc and the module cannot disagree. The
    previous assertion covered one direction (every module type is mentioned
    somewhere) and would not have noticed WIKI.md documenting a tenth type the
    code rejects, which is the very defect this PR was opened to fix, in the
    other direction.
    """
    from claude_obsidian.page_schema import PAGE_TYPES

    documented = _documented_page_types()
    assert_true(
        "the WIKI.md type table was found and parsed",
        len(documented) > 0,
        hint="header `| Type | Purpose |` missing or table empty",
    )
    assert_eq(
        "WIKI.md's table and PAGE_TYPES hold the same values",
        sorted(PAGE_TYPES),
        sorted(documented),
    )


def _documented_page_statuses() -> list[str]:
    """Page statuses read from WIKI.md's Common statuses paragraph."""
    text = (ROOT / "WIKI.md").read_text(encoding="utf-8")
    match = re.search(
        r"Common statuses\s*\([^)]*\)\s*are\s+(.*?)\.\s+Use\s+only\s+statuses",
        text,
        re.S,
    )
    if match is None:
        return []
    return re.findall(r"`([a-z][a-z0-9-]*)`", match.group(1))


def test_page_statuses_match_documented_list():
    """Keep WIKI.md's status list and PAGE_STATUSES synced in both directions."""
    from claude_obsidian.page_schema import PAGE_STATUSES

    documented = _documented_page_statuses()
    assert_true(
        "the WIKI.md Common statuses paragraph was found and parsed",
        len(documented) > 0,
        hint="Common statuses paragraph missing or unparseable",
    )
    assert_eq(
        "WIKI.md's Common statuses and PAGE_STATUSES hold the same values",
        sorted(PAGE_STATUSES),
        sorted(documented),
    )


def test_route_reads_a_hostile_title_from_a_file():
    with tempfile.TemporaryDirectory() as directory:
        base = Path(directory)
        vault = base / "vault"
        (vault / "wiki").mkdir(parents=True)
        name_file = base / "title.txt"

        def route(raw, *extra, target=name_file):
            name_file.write_bytes(raw)
            return subprocess.run(
                [sys.executable, str(HELPER), "--vault", str(vault), "route", "source",
                 "--name-file", str(target), *extra],
                cwd=base, capture_output=True, timeout=10,
            )

        canary = base / "canary"
        for title, expected in (
            ("Report $(touch canary)", "Report touch canary"),
            ("Report `touch canary`", "Report touch canary"),
            ("Say \"hi\" and 'bye'", "Say hi and bye"),
            ("A & B; rm -rf ~ (new)", "A B rm -rf ~ new"),
            ("--vault /etc", "vault etc"),
            ("-rf Ölçü 東京", "rf Ölçü 東京"),
        ):
            for ending in ("", "\n", "\r\n"):
                result = route((title + ending).encode("utf-8"))
                assert_eq(f"{title!a}{ending!a} rc", 0, result.returncode)
                assert_eq(
                    f"{title!a}{ending!a} path",
                    f"wiki/sources/{expected}.md",
                    result.stdout.decode("utf-8").rstrip("\r\n"),
                )
        assert_true("no title was executed", not canary.exists())

        assert_eq("BOM is not part of the name", b"wiki/sources/Title.md",
                  route(b"\xef\xbb\xbfTitle").stdout.strip())
        for label, raw in (
            ("two lines", b"Title\n$(touch canary)\n"),
            ("empty", b""),
            ("blank", b"  \n"),
            ("not UTF-8", b"caf\xe9"),
            ("too large", b"x" * (wm.MAX_NAME_FILE_BYTES + 1)),
            ("invisible character", "zero\u200bwidth".encode("utf-8")),
        ):
            result = route(raw)
            stderr = result.stderr.decode("utf-8")
            assert_eq(f"{label} name is refused", 2, result.returncode)
            assert_true(f"{label} has a clear error", "ERR:" in stderr and "Traceback" not in stderr)
            assert_eq(f"{label} prints no path", b"", result.stdout)
        for label, target in (("missing", base / "none.txt"), ("directory", vault)):
            result = route(b"Title", target=target)
            assert_eq(f"{label} name file is refused", 2, result.returncode)
            assert_true(f"{label} has no traceback", b"Traceback" not in result.stderr)
        assert_eq("name and file together are refused", 2, route(b"Title", "Other").returncode)
        assert_eq("routing writes nothing", [vault / "wiki"], list(vault.rglob("*")))


def test_positional_name_still_works_in_every_order():
    with tempfile.TemporaryDirectory() as directory:
        vault = Path(directory)
        (vault / "wiki").mkdir()
        for arguments in (
            ["concept", "My Note", "--mode", "generic"],
            ["concept", "--mode", "generic", "My Note"],
            ["--mode", "generic", "concept", "My Note"],
        ):
            result = subprocess.run(
                [sys.executable, str(HELPER), "--vault", str(vault), "route", *arguments],
                capture_output=True, text=True, timeout=10,
            )
            assert_eq(f"route {arguments}", "wiki/concepts/My Note.md", result.stdout.strip())
        nameless = subprocess.run(
            [sys.executable, str(HELPER), "--vault", str(vault), "route", "concept"],
            capture_output=True, text=True, timeout=10,
        )
        assert_eq("a missing name is a usage error", 2, nameless.returncode)


def test_skill_never_puts_a_title_in_a_command():
    skill = (ROOT / "skills" / "wiki-mode" / "SKILL.md").read_text(encoding="utf-8")
    routes = [line for line in skill.splitlines() if re.search(r'"\$MODE_HELPER".* route ', line)]
    assert_true("skill shows route commands", bool(routes))
    assert_true("every route reads a file", all('--name-file "$NAME_FILE"' in r for r in routes))


def test_help_documents_exit_codes():
    for script, codes in (("wiki-mode.py", (0, 2, 4, 5, 6)),):
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / script), "--help"],
            capture_output=True, text=True, timeout=10,
        )
        assert_eq(f"{script} --help exits 0", 0, result.returncode)
        section = result.stdout.partition("Exit codes:")[2]
        listed = tuple(int(code) for code in re.findall(r"^  (\d+)[: ]", section, re.M))
        assert_eq(f"{script} --help lists its exit codes", codes, listed)


def test_nfc_normalization_and_double_dash_cli():
    import unicodedata

    nfd = "Cafe\u0301"
    nfc = unicodedata.normalize("NFC", nfd)
    assert_eq("slugify normalizes NFD to NFC", nfc, wm.slugify(nfd))
    assert_eq("safe_name normalizes NFD to NFC", nfc, wm.safe_name(nfd))
    cfg = wm.default_config()
    routed = wm.route_path("generic", "concept", nfd, cfg)
    assert_eq("routed path is NFC normalized", f"wiki/concepts/{nfc}.md", routed)
    try:
        wm.validate_wiki_route(f"wiki/concepts/{nfd}.md")
    except ValueError:
        print("OK   validate_wiki_route rejects NFD path")
    else:
        raise Fail("FAIL validate_wiki_route must reject non-NFC paths")

    with tempfile.TemporaryDirectory() as directory:
        vault = Path(directory)
        (vault / ".obsidian").mkdir()
        result = subprocess.run(
            [
                sys.executable,
                str(HELPER),
                "--vault",
                str(vault),
                "route",
                "concept",
                "--",
                "--vault",
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert_eq("double-dash preserves --vault as positional name", 0, result.returncode)
        assert_eq("routed name after double-dash", "wiki/concepts/vault.md", result.stdout.strip())


def main():
    print("=== test_wiki_mode.py ===")
    test_nfc_normalization_and_double_dash_cli()
    test_load_config_defaults_to_generic_when_absent()
    test_load_existing_config()
    test_corrupted_config_fails_closed()
    test_generic_routing()
    test_lyt_routing()
    test_para_routing()
    test_zettelkasten_routing()
    test_mint_zettel_id_format()
    test_mint_zettel_id_collision_resistance()
    test_slugify()
    test_slugify_extended_unicode()
    test_routes_bound_portable_component_bytes()
    test_safe_name_strips_path_separators()
    test_safe_name_strips_obsidian_link_syntax()
    test_routed_path_runs_nothing_in_a_shell()
    test_route_mentions_a_page_filed_under_its_older_name()
    test_generic_source_and_question_reuse_legacy_slug_pages()
    test_route_path_blocks_traversal_for_generic_entity_and_concept()
    test_route_path_blocks_traversal_for_para_entity_and_concept()
    test_mode_folder_overrides_and_final_routes_are_confined_to_wiki()
    test_cli_route_mode_override_previews_without_writing()
    test_cli_route_emits_utf8_under_a_legacy_console_encoding()
    test_cli_route_mode_override_rejects_invalid()
    test_invalid_content_type_raises()
    test_cli_get_returns_mode()
    test_cli_get_rejects_existing_corrupt_config()
    test_cli_id_returns_timestamp()
    test_cli_route_returns_path()
    test_cli_set_is_unavailable()
    test_cli_templates_lists_six()
    test_routable_types_are_derived_not_restated()
    test_routable_types_cannot_escape_the_page_vocabulary()
    test_question_is_routable_in_every_mode()
    test_unroutable_valid_type_is_distinguished_from_unknown_type()
    test_route_rejection_exit_codes_reach_the_command_line()
    test_legacy_research_alias_keeps_its_exact_destinations()
    test_legacy_mode_json_on_disk_routes_through_both_callers()
    test_page_vocabulary_matches_the_documented_table()
    test_page_statuses_match_documented_list()
    test_route_reads_a_hostile_title_from_a_file()
    test_positional_name_still_works_in_every_order()
    test_skill_never_puts_a_title_in_a_command()
    test_help_documents_exit_codes()
    print("\nAll wiki-mode tests passed.")


if __name__ == "__main__":
    main()
