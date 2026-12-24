#!/usr/bin/env python3
"""wiki-mode.py: read + route helper for v1.8 methodology modes.

Single source of truth for "which mode is this vault in" and "where should
new content of type X be filed under mode Y." Consumed by:

  - skills/wiki-ingest/SKILL.md  (where to file new source/entity/concept pages)
  - skills/save/SKILL.md         (where to file session notes)
  - skills/autoresearch/SKILL.md (where to file research output)
  - scripts/setup-mode.sh            (delegates configuration to the transaction core)

If `.vault-meta/mode.json` is absent → mode = "generic" → behavior identical
to v1.7. No skill needs to special-case the missing-config path.

CLI:
  wiki-mode.py --vault PATH get         # select a vault explicitly
  wiki-mode.py get                      # print current mode (default: generic)
  wiki-mode.py config                   # print full config JSON
  wiki-mode.py route TYPE NAME          # print suggested path for new content
                                        # TYPE: source|entity|concept|session|research
  wiki-mode.py route TYPE --name-file PATH
                                        # read NAME from a UTF-8 file, so a title
                                        # from a source never enters a shell command
  wiki-mode.py id                       # mint a Zettelkasten ID (timestamp)
  wiki-mode.py templates                # list per-mode template files

Exit codes:
  0: success
  2: usage error, unsafe vault path, or a name that cannot be filed
  4: unknown content type
  5: existing mode configuration is invalid
  6: valid page type that has no filing destination
"""

import argparse
import hashlib
import json
import os
import re
import stat
import sys
import unicodedata
import uuid
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from claude_obsidian.hook_adapter import force_utf8_stdio
from claude_obsidian.ledgers import strict_json_loads
from claude_obsidian.mode_config import (
    DEFAULT_MODE_CONFIG as DEFAULT_CONFIG,
    VALID_MODES,
    ZETTEL_ID_FORMAT,
    validate_mode_folders,
    validate_wiki_route,
)
from claude_obsidian.page_schema import (
    LEGACY_TYPE_ALIASES,
    ROUTABLE_TYPES,
    route_rejection,
)
from claude_obsidian.paths import (
    RESERVED_WINDOWS_DEVICE_NAMES,
    VaultSelectionError,
    read_open_flags,
    resolve_vault_root,
    short_system_errors,
    shown_path,
)
from claude_obsidian.transaction import (
    TransactionError,
    _safe_vault_path,
    read_vault_regular,
)

VAULT_ROOT = Path.cwd().resolve()
META_DIR = VAULT_ROOT / ".vault-meta"
MODE_PATH = META_DIR / "mode.json"

# Derived, never restated: claude_obsidian.page_schema is the one declaration.
# The legacy `research` alias stays accepted on the command line.
VALID_TYPES = ROUTABLE_TYPES + tuple(LEGACY_TYPE_ALIASES)
MAX_COMPONENT_BYTES = 255
MAX_NAME_FILE_BYTES = 4096
_WINDOWS_RESERVED_STEMS = RESERVED_WINDOWS_DEVICE_NAMES


def default_config():
    """Return an isolated copy so partial config merges never mutate defaults."""
    return json.loads(json.dumps(DEFAULT_CONFIG))


def configure_vault(explicit=None):
    """Select vault state independently from the plugin installation root."""
    global VAULT_ROOT, META_DIR, MODE_PATH
    try:
        selection = resolve_vault_root(
            explicit,
            start=Path.cwd(),
            plugin_root=PLUGIN_ROOT,
        )
    except VaultSelectionError as exc:
        print(f"ERR {exc.code}: {exc}", file=sys.stderr)
        return False
    VAULT_ROOT = selection.root
    META_DIR = VAULT_ROOT / ".vault-meta"
    MODE_PATH = META_DIR / "mode.json"
    try:
        _safe_vault_path(VAULT_ROOT, ".vault-meta")
        _safe_vault_path(VAULT_ROOT, ".vault-meta/mode.json")
    except (VaultSelectionError, TransactionError) as exc:
        print(f"ERR {exc.code}: {exc}", file=sys.stderr)
        return False
    return True


def load_config():
    """Return parsed mode.json, or DEFAULT_CONFIG with mode='generic' if absent."""
    try:
        raw = read_vault_regular(
            VAULT_ROOT,
            ".vault-meta/mode.json",
            limit=1024 * 1024,
        )
    except TransactionError as exc:
        print(f"ERR {exc.code}: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc
    if raw is None:
        return default_config()
    try:
        loaded = strict_json_loads(raw.decode("utf-8"))
        if not isinstance(loaded, dict) or loaded.get("mode", "generic") not in VALID_MODES:
            raise ValueError("root must be an object with a supported mode")
        # Merge with defaults so partially-configured files still work
        merged = default_config()
        merged["mode"] = loaded.get("mode", "generic")
        merged["configured_at"] = loaded.get("configured_at")
        loaded_config = loaded.get("config", {})
        if not isinstance(loaded_config, dict):
            raise ValueError("config must be an object")
        for k, v in loaded_config.items():
            if k in merged["config"] and isinstance(v, dict):
                merged["config"][k].update(v)
        # The historical field was descriptive and the helper never executed
        # custom formats. Report the effective allocator format so legacy
        # metadata cannot contradict routing behavior. A reviewed `mode set`
        # persists this normalized value through the transaction core.
        merged["config"]["zettelkasten"]["id_format"] = ZETTEL_ID_FORMAT
        validate_mode_folders(merged)
        return merged
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as e:
        print(f"ERR: cannot parse {shown_path(MODE_PATH)}: {e}", file=sys.stderr)
        print(
            "  Existing mode configuration is invalid; repair it before routing.",
            file=sys.stderr,
        )
        raise SystemExit(5) from e

def slugify(name):
    """Filesystem-safe slug; matches the convention used by the existing skills.
    Any run of non-word, non-hyphen characters becomes a single hyphen so that
    'v1.8 launch! prep?' -> 'v1-8-launch-prep' (not 'v18launchprep').
    Unicode word characters (CJK, accented Latin, Cyrillic, etc.) are preserved.
    """
    name = unicodedata.normalize("NFC", name)
    s = re.sub(r"[^\w\-]+", "-", name, flags=re.UNICODE)
    s = re.sub(r"-+", "-", s).strip("-")
    return s or "untitled"


# Characters with a meaning in a shell, also inside double or single quotes. The
# routed path is a file name that people and agents paste into commands.
_SHELL_CHARACTERS = re.compile(r"[$`;&'()]+")


def safe_name(name):
    """Sanitize a name that intentionally preserves case + spaces
    (entity/concept/source/question).
    Strips path separators, null bytes, control characters, and leading dots or
    hyphens so the returned string cannot escape its parent directory or be
    interpreted as a hidden file or flag. Spaces and case are preserved.
    Obsidian link syntax (``#``, ``^``, ``[``, ``]``) is also stripped, since a
    filename holding it cannot be the target of a wikilink. Shell characters are
    stripped as well.
    """
    return _portable_name(_SHELL_CHARACTERS.sub("", unicodedata.normalize("NFC", name)))


def _portable_name(name):
    name = unicodedata.normalize("NFC", name)
    cleaned = re.sub(r"[/\\\x00-\x1f\x7f<>:\"|?*#^\[\]\ud800-\udfff]+", "", name)
    cleaned = re.sub(r" {2,}", " ", cleaned)
    cleaned = cleaned.lstrip(".- ").rstrip(". ")
    return cleaned or "untitled"


def _portable_stem(stem):
    """Return a non-reserved filename stem for common desktop filesystems."""
    candidate = stem.rstrip(". ") or "untitled"
    # Windows treats a device token as reserved even when another extension is
    # appended (for example, CON.txt). Superscript 1/2/3 are also recognized as
    # COM/LPT digits by the Win32 namespace.
    device_token = candidate.split(".", 1)[0].rstrip(". ").upper()
    numbered_device = re.fullmatch(r"(?:COM|LPT)(?:[1-9]|[¹²³])", device_token)
    if device_token in _WINDOWS_RESERVED_STEMS or numbered_device:
        candidate = "_" + candidate
    return candidate


def _bounded_stem(stem, max_bytes):
    """Fit a stem in a UTF-8 byte budget without splitting a code point.

    When truncation is necessary, retain a deterministic SHA-256 suffix so two
    long names with the same visible prefix do not silently alias.
    """
    candidate = _portable_stem(stem)
    encoded = candidate.encode("utf-8")
    if len(encoded) <= max_bytes:
        return candidate
    digest_suffix = "-" + hashlib.sha256(encoded).hexdigest()[:16]
    prefix_budget = max_bytes - len(digest_suffix.encode("ascii"))
    if prefix_budget < 1:
        raise ValueError("filename byte budget is too small")
    readable = encoded[:prefix_budget].decode("utf-8", errors="ignore")
    readable = readable.rstrip("-. ") or "u"
    result = readable + digest_suffix
    if len(result.encode("utf-8")) > max_bytes:
        raise AssertionError("bounded filename stem exceeded its byte budget")
    return result


def _markdown_filename(stem, prefix=""):
    """Build one portable Markdown leaf component within the 255-byte floor."""
    suffix = ".md"
    fixed_bytes = len(prefix.encode("utf-8")) + len(suffix.encode("ascii"))
    bounded = _bounded_stem(stem, MAX_COMPONENT_BYTES - fixed_bytes)
    filename = prefix + bounded + suffix
    if len(filename.encode("utf-8")) > MAX_COMPONENT_BYTES:
        raise AssertionError("Markdown filename exceeded its component limit")
    return filename


def _existing_page(relative):
    """Return True when a regular, non-link file already exists at a vault path."""
    try:
        return stat.S_ISREG((VAULT_ROOT / relative).lstat().st_mode)
    except (OSError, ValueError):
        return False


def _older_name_exists(relative, name):
    """Whether a page has the file name this title got before 4.0.0.

    Its shell characters were kept then. Only the fact is reported, never the name.
    """
    older = _markdown_filename(_portable_name(name))
    folder, _, routed = relative.rpartition("/")
    return routed == _markdown_filename(safe_name(name)) != older and _existing_page(f"{folder}/{older}")


def mint_zettel_id():
    """Return a time-sortable UTC prefix plus an independent UUIDv4 nonce.

    Wall-clock microseconds alone are not injective: rapid calls can observe the
    same clock value, and separate processes have no shared counter. The UUIDv4
    suffix makes IDs collision-resistant across batches and processes without
    writing allocator state or weakening this helper's read-only contract.
    Existing timestamp-only filenames remain valid and are never renamed.
    """
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S%f")
    return f"{timestamp}-{uuid.uuid4().hex}"


def route_path(mode, content_type, name, cfg):
    """Return the suggested vault-relative path for new content under `mode`."""
    rejection = route_rejection(content_type)
    if rejection is not None:
        # Was a bare SystemExit(4) for both cases: a caller could not tell a typo
        # from a valid page type that simply has no filing destination. The
        # message says which, and so does the exit code, so a script branching on
        # `$?` gains the distinction too, not just a human reading stderr.
        print(f"ERR: {rejection.message}", file=sys.stderr)
        raise SystemExit(rejection.exit_code)
    slug = slugify(name)

    raw = safe_name(name)  # case + spaces preserved, but path-traversal stripped

    if mode == "generic":
        g = cfg["config"]["generic"]
        mapping = {
            # Source and question pages are linked by title, so keep its
            # spaces and case.
            "source":   g["sources_folder"] + _markdown_filename(raw),
            "entity":   g["entities_folder"] + _markdown_filename(raw),
            "concept":  g["concepts_folder"] + _markdown_filename(raw),
            "session":  g["sessions_folder"] + _markdown_filename(slug),
            "question": g["questions_folder"] + _markdown_filename(raw),
            # Legacy alias of `concept`; its existing destination is preserved
            # rather than rewritten, so accepted calls keep their exact paths.
            "research": g["concepts_folder"] + _markdown_filename(raw),
        }
        result = mapping[content_type]
        if content_type in {"source", "question"}:
            # Before 3.0.0 these routes were slugged. Keep filing to a page an
            # earlier route created rather than suggesting a duplicate.
            folder = g["sources_folder" if content_type == "source" else "questions_folder"]
            legacy = folder + _markdown_filename(slug)
            if legacy != result and _existing_page(legacy) and not _existing_page(result):
                result = legacy

    elif mode == "lyt":
        notes = cfg["config"]["lyt"]["notes_folder"]
        # All atomic notes flat in wiki/notes/; routing is the same regardless of type
        result = notes + _markdown_filename(slug)

    elif mode == "para":
        p = cfg["config"]["para"]
        research_stem = _bounded_stem(slug, MAX_COMPONENT_BYTES - len(".md"))
        mapping = {
            # New sources land in resources/<topic>/ (we use a generic 'incoming' bucket;
            # the user will sort into specific topics via their own workflow)
            "source":   p["resources_folder"] + "incoming/" + _markdown_filename(slug),
            "entity":   p["resources_folder"] + "people/" + _markdown_filename(raw),
            "concept":  p["resources_folder"] + "concepts/" + _markdown_filename(raw),
            # Session notes land in projects/inbox/; user reroutes to specific projects
            "session":  p["projects_folder"] + "inbox/" + _markdown_filename(slug),
            "question": p["resources_folder"] + "questions/" + _markdown_filename(slug),
            "research": p["resources_folder"] + research_stem + "/" + research_stem + ".md",
        }
        result = mapping[content_type]

    elif mode == "zettelkasten":
        z = cfg["config"]["zettelkasten"]
        zid = mint_zettel_id()
        result = z["root_folder"] + _markdown_filename(slug, prefix=f"{zid}-")

    else:
        raise SystemExit(3)
    return validate_wiki_route(result)


def read_name_file(path):
    """Return the one-line UTF-8 name stored in a small regular file."""
    descriptor = os.open(path, read_open_flags())
    with os.fdopen(descriptor, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise ValueError("it is not a regular file")
        raw = handle.read(MAX_NAME_FILE_BYTES + 1)
    if len(raw) > MAX_NAME_FILE_BYTES:
        raise ValueError(f"it is larger than {MAX_NAME_FILE_BYTES} bytes")
    lines = raw.decode("utf-8-sig").splitlines()
    if len(lines) != 1 or not lines[0].strip():
        raise ValueError("it must hold exactly one non-empty line")
    return lines[0]


def main(argv=None):
    force_utf8_stdio()
    # Accept --vault after the subcommand as well as before it. Extract it in a
    # tiny pre-pass, then let the existing subparser validate everything else.
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if "--" in raw_argv:
        sep = raw_argv.index("--")
        head_argv, tail_argv = raw_argv[:sep], raw_argv[sep:]
    else:
        head_argv, tail_argv = raw_argv, []
    uses_name_file = any(
        item == "--name-file" or item.startswith("--name-file=") for item in head_argv
    )
    parser = argparse.ArgumentParser(
        description="Methodology-mode router: suggest where a note belongs.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Exit codes:" + (__doc__ or "").partition("Exit codes:")[2],
    )
    parser.add_argument("--vault", help="Explicit vault root (overrides environment and cwd discovery)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("get", help="Print current mode")
    sub.add_parser("config", help="Print full config JSON")

    sp_route = sub.add_parser("route", help="Print suggested vault path for new content")
    # No argparse `choices` here on purpose: it rejects before route_path runs, so
    # every bad type produced the same usage dump and a valid-but-unroutable type
    # was indistinguishable from a typo. route_path owns the explanation.
    sp_route.add_argument(
        "type",
        metavar="TYPE",
        help="Page type to file. Routable: " + ", ".join(VALID_TYPES),
    )
    # An optional positional would break `route TYPE --mode MODE NAME`, so NAME
    # is required exactly when --name-file is absent.
    if not uses_name_file:
        sp_route.add_argument("name", help="Content name (will be slugified for filenames)")
    sp_route.add_argument(
        "--name-file",
        metavar="PATH",
        help="Read the name from this UTF-8 file (one line, at most "
             f"{MAX_NAME_FILE_BYTES} bytes) instead of NAME",
    )
    sp_route.add_argument("--mode", choices=VALID_MODES, default=None,
                          help="Preview routing under MODE without writing mode.json (default: use current vault mode)")

    sub.add_parser("id", help="Mint a Zettelkasten ID (timestamp)")
    sub.add_parser("templates", help="List per-mode template files")

    vault_parser = argparse.ArgumentParser(add_help=False)
    vault_parser.add_argument("--vault")
    vault_args, remaining_head = vault_parser.parse_known_args(head_argv)
    args = parser.parse_args(remaining_head + tail_argv)
    args.vault = vault_args.vault
    if not configure_vault(args.vault):
        return 2
    cfg = load_config()

    if args.cmd == "get":
        print(cfg["mode"])
        return 0

    if args.cmd == "config":
        print(json.dumps(cfg, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "route":
        active_mode = args.mode if args.mode else cfg["mode"]
        if args.name_file is None:
            name = args.name
        else:
            try:
                name = read_name_file(args.name_file)
            except (OSError, ValueError) as exc:
                print(f"ERR: cannot use --name-file: {exc}", file=sys.stderr)
                return 2
        try:
            path = route_path(active_mode, args.type, name, cfg)
        except ValueError as exc:
            print(
                f"ERR: this name cannot be filed: {exc}. Remove invisible or "
                "control characters from it.",
                file=sys.stderr,
            )
            return 2
        if _older_name_exists(path, name):
            print(
                "NOTE: this title already has a page under its older file name, with "
                "characters that new names leave out. Update that page instead of adding one.",
                file=sys.stderr,
            )
        print(path)
        return 0

    if args.cmd == "id":
        print(mint_zettel_id())
        return 0

    if args.cmd == "templates":
        templates_dir = PLUGIN_ROOT / "skills" / "wiki-mode" / "templates"
        if not templates_dir.is_dir():
            print(f"ERR: templates dir missing: {templates_dir}", file=sys.stderr)
            return 2
        for f in sorted(templates_dir.rglob("*.md")):
            print(str(f.relative_to(PLUGIN_ROOT)))
        return 0

    return 2


if __name__ == "__main__":
    with short_system_errors():
        sys.exit(main())
