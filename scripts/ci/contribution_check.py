#!/usr/bin/env python3
"""List what a reviewer must look at by hand in a contribution.

Compares two commits with "git diff" and prints a Markdown report: new URLs and
hosts, new imports from outside the standard library, install commands, hidden
characters, new executable files, links, submodules and binaries, and every
change to hooks, workflows, installers, dependency files, manifests, agents
and skills.

The diff is read as data. Nothing from it is run or imported, and every value is
printed as escaped ASCII, so it cannot act as Markdown, HTML or a workflow
command. A finding is a question for a person, not a verdict. An address that is
put together at run time is not seen, so the report does not replace reading
the diff.

Exit codes:
  0  report printed, with or without findings
  1  only with --strict: there are findings
  2  bad arguments or a Git error
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

sys.dont_write_bytecode = True  # python -I ignores the environment variable
sys.path.insert(0, str(Path(__file__).resolve().parent))

from hidden_unicode import codes  # noqa: E402

URL = re.compile(r"(?i)[a-z][a-z0-9+.-]{0,30}://[^\s\"'<>`)\]}\\]+")
# An address without a scheme: a www name, user@host:path, an IPv4 address, or
# a name under a common top level domain that is followed by a path, port or quote.
BARE_HOST = re.compile(
    r"(?i)(?<![\w.@-])(?<![^/]/)(?:www\.[\w.-]+\w|[\w.-]+@[\w-]+(?:\.[\w-]+)+(?=:)|\d{1,3}(?:\.\d{1,3}){3}|"
    r"(?:[\w-]+\.)+(?:ai|app|cloud|cn|co|com|dev|gg|info|io|link|ly|me|net|online|org|ru|site|store|top|xyz)"
    r"(?=[/:\"'`]))(?![\w-])"
)
IMPORT = re.compile(r"(?:^|[;:])\s*(?:from\s+([\w.]+)\s+import\b|import\s+([\w.][^;#]*))")
DYNAMIC_IMPORT = re.compile(r"__import__\s*\(|\bimport_module\s*\(")
INSTALL = re.compile(
    r"(?i)\b(?:pipx?3?|uv|npm|pnpm|yarn|bun|brew|cargo|gem|go|apt|apt-get|dnf)\s+(?:-\S+\s+)*"
    r"(?:install|add|i|tool|get)\b|\b(?:npx|uvx|bunx|pnpx)\s|\b(?:curl|wget)\b.*\|\s*(?:sudo\s+)?\w*sh\b"
)
# Between the words of a command that is written as a list, as in ["pip", "install"].
LIST_MARKS = re.compile(r"""[\"'\s,\[\]()]+""")
AREAS = (
    ("Approval gate and its callers", re.compile(
        r"(?:^|/)(?:approval[^/]*|cli|capture|transaction|contextual-prefix|tiling-check|rerank|retrieve)\.py$")),
    ("Hooks", re.compile(r"(?:^|/)hooks?/|(?:^|/)[^/]*hook[^/]*\.(?:json|py|sh|js|ps1)$")),
    ("Workflows and GitHub settings", re.compile(r"^\.github/|(?:^|/)action\.ya?ml$|(?:^|/)codeowners$")),
    ("Installers and CI scripts", re.compile(r"^scripts/(?:setup-|ci/)|(?:^|/)(?:install|setup)[^/]*\.(?:sh|ps1|py|js|cmd|bat)$|(?:^|/)makefile$")),
    ("Dependency files", re.compile(
        r"(?:^|/)(?:[^/]*requirements[^/]*\.(?:txt|in)|pyproject\.toml|setup\.cfg|pipfile[^/]*|package(?:-lock)?\.json|"
        r"[^/]*\.lock|pnpm-lock\.yaml|dockerfile[^/]*|containerfile[^/]*|go\.mod|cargo\.toml|gemfile|\.gitmodules)$")),
    ("Manifests and settings", re.compile(
        r"(?:^|/)\.(?:claude|claude-plugin|codex|cursor|windsurf|gemini|vscode|git[^/]*)(?:/|$)|"
        r"(?:^|/)(?:\.mcp|gemini-extension|public-marketplace|release-allowlist|capabilities|adapters|product-contract)\.json$")),
    ("Agent instructions", re.compile(
        r"(?:^|/)(?:agents|skills|commands)/|(?:^|/)(?:agents|claude|gemini|zcode|skill|copilot-instructions)[^/]*\.md$")),
)
BINARY_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".pdf", ".zip"}
STATUS = {"A": "added", "D": "deleted", "M": "changed", "T": "type changed"}
SPECIAL_MODES = {"100755": "executable", "120000": "symbolic link", "160000": "submodule"}
MAX_VALUE = 200
MAX_LINE = 5000


class GitError(RuntimeError):
    pass


def git(root: Path, *args: str) -> bytes:
    result = subprocess.run(
        ["git", "-C", str(root), "--literal-pathspecs", *args], capture_output=True
    )
    if result.returncode:
        raise GitError(result.stderr.decode("utf-8", "replace").strip() or f"git {args[0]} failed")
    return result.stdout


def show(value: str) -> str:
    """One line of printable ASCII that is inert in Markdown, HTML and Actions logs."""

    if len(value) > MAX_VALUE:
        value = value[:MAX_VALUE] + f" ... ({len(value)} characters)"
    escaped = []
    for char in value:
        if not " " <= char <= "~":
            char = ascii(char)[1:-1]
        elif char in "\\`<>":
            char = f"\\x{ord(char):02x}"
        escaped.append(char)
    return "".join(escaped).replace("::", ":\\x3a").replace("##[", "#\\x23[")


def commit(root: Path, name: str) -> str:
    resolved = git(root, "rev-parse", "--verify", "--quiet", "--end-of-options", name + "^{commit}")
    return resolved.decode("ascii").strip()


def host_of(url: str) -> str:
    """The host of a URL or of a bare address, without user, port or path."""

    authority = re.split(r"[/?#]", url.split("://", 1)[-1], maxsplit=1)[0]
    return authority.rsplit("@", 1)[-1].split(":", 1)[0].rstrip(".").lower()


def addresses(text: str) -> set[str]:
    text = text.replace("\\/", "/")
    found = {match.rstrip(".,;:!?*_|") for match in URL.findall(text)}
    return found | set(BARE_HOST.findall(URL.sub(" ", text)))


def imports(line: str) -> set[str]:
    names = set()
    for source, plain in IMPORT.findall(line):
        parts = [source] if source else [part.split()[0] for part in plain.split(",") if part.strip()]
        names |= {part.split(".")[0] for part in parts}
    return names - {""}


class Base:
    """What the base commit already contains."""

    def __init__(self, root: Path, revision: str) -> None:
        listing = git(root, "ls-tree", "-r", "-z", revision).decode("utf-8", "replace")
        entries = [entry.split("\t", 1) for entry in listing.split("\0") if entry]
        blobs = {PurePosixPath(name): meta.split()[2] for meta, name in entries if " blob " in meta}
        paths = list(blobs)
        self.modules = {path.stem for path in paths if path.suffix == ".py"}
        self.modules |= {path.parent.name for path in paths if path.name == "__init__.py"}
        self.addresses: set[str] = set()
        for path, blob in blobs.items():
            if path.suffix.lower() in BINARY_SUFFIXES:
                continue
            data = git(root, "cat-file", "blob", blob)
            if b"\0" not in data:
                self.addresses |= addresses(data.decode("utf-8", "replace"))
        self.hosts = {host_of(address) for address in self.addresses}


def added_lines(root: Path, base: str, head: str, path: str) -> tuple[list[tuple[int, str]], int]:
    """The added lines with their new line numbers, and the number of removed lines."""

    diff = git(
        root, "diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--no-color",
        "--text", "--unified=0", base, head, "--", path,
    ).decode("utf-8", "replace")
    added: list[tuple[int, str]] = []
    removed = number = 0
    in_hunk = False
    for line in diff.split("\n"):
        start = re.match(r"@@ -\S+ \+(\d+)", line)
        if start:
            number, in_hunk = int(start.group(1)), True
        elif in_hunk and line.startswith("+"):
            added.append((number, line[1:]))
            number += 1
        elif in_hunk and line.startswith("-"):
            removed += 1
    return added, removed


def changed_files(root: Path, base: str, head: str) -> list[tuple[str, str, str, str]]:
    """(status, old mode, new mode, path) for every changed file."""

    raw = git(root, "diff", "--raw", "-z", "--no-renames", "--no-ext-diff", base, head)
    fields = raw.decode("utf-8", "surrogateescape").split("\0")
    files = []
    for meta, path in zip(fields[::2], fields[1::2]):
        old_mode, new_mode, _, _, status = meta.lstrip(":").split(" ")
        files.append((status[:1], old_mode, new_mode, path))
    return files


def collect(root: Path, base: str, head: str) -> dict[str, list[str]]:
    known = Base(root, base)
    found: dict[str, list[str]] = {
        "New hosts": [], "New URLs and addresses": [],
        "Imports from outside the standard library": [], "Install commands": [],
        "Hidden characters": [], "New executable files, links and submodules": [],
        "Binary files": [], "Very long lines": [], **{title: [] for title, _ in AREAS},
    }
    hosts: set[str] = set()
    for status, old_mode, new_mode, path in changed_files(root, base, head):
        added, removed = ([], 0) if new_mode == "160000" else added_lines(root, base, head, path)
        for title, pattern in AREAS:
            if pattern.search(path.lower()):
                counts = f"{STATUS.get(status, status)}, {len(added)} lines added, {removed} removed"
                found[title].append(f"{show(path)} ({counts})")
        if new_mode in SPECIAL_MODES and new_mode != old_mode:
            found["New executable files, links and submodules"].append(
                f"{show(path)} ({SPECIAL_MODES[new_mode]})"
            )
        for code in codes(path):
            found["Hidden characters"].append(f"{show(path)} ({code} in the file name)")
        if any("\0" in line for _, line in added):
            found["Binary files"].append(f"{show(path)} (content not checked)")
            continue
        for number, line in added:
            where = f"{show(path)}:{number}"
            for address in sorted(addresses(line) - known.addresses):
                host = host_of(address)
                if host and host not in known.hosts and host not in hosts:
                    hosts.add(host)
                    found["New hosts"].append(f"{show(host)} (first at {where})")
                found["New URLs and addresses"].append(f"{where}: {show(address)}")
            for code in codes(line):
                found["Hidden characters"].append(f"{where}: {code}")
            if len(line) > MAX_LINE:
                found["Very long lines"].append(f"{where}: {len(line)} characters, read it whole")
                line = line[:MAX_LINE]
            if INSTALL.search(line) or INSTALL.search(LIST_MARKS.sub(" ", line)):
                found["Install commands"].append(f"{where}: {show(line.strip())}")
            if path.endswith(".py") or new_mode == "100755":
                for name in sorted(imports(line) - sys.stdlib_module_names - known.modules):
                    found["Imports from outside the standard library"].append(f"{where}: {show(name)}")
                if DYNAMIC_IMPORT.search(line):
                    found["Imports from outside the standard library"].append(
                        f"{where}: loads a module by name: {show(line.strip())}"
                    )
    return found


def render(found: dict[str, list[str]], base: str, head: str, limit: int) -> str:
    lines = [
        "# Contribution check", "",
        f"Base {base[:12]}, head {head[:12]}. Each entry needs a look by a person. "
        "The text in the boxes is quoted from the contribution and is data, not advice.", "",
    ]
    for title, items in found.items():
        if not items:
            continue
        lines += [f"## {title}: {len(items)}", "", "```text", *items[:limit]]
        if len(items) > limit:
            lines.append(f"... {len(items) - limit} more not shown. Run the script yourself with --limit {len(items)}.")
        lines += ["```", ""]
    clear = [title for title, items in found.items() if not items]
    if clear:
        lines += ["No pattern matched for: " + ", ".join(clear) + ".", ""]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--base", required=True, help="commit the contribution starts from")
    parser.add_argument("--head", required=True, help="last commit of the contribution")
    parser.add_argument("--repo", type=Path, default=Path("."), help="Git checkout (default: here)")
    parser.add_argument("--limit", type=int, default=100, help="entries shown per section (default: 100)")
    parser.add_argument("--strict", action="store_true", help="exit 1 when there are findings")
    args = parser.parse_args(argv)
    if args.limit < 1:
        parser.error("--limit must be 1 or more")
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        head = commit(args.repo, args.head)
        base = git(args.repo, "merge-base", commit(args.repo, args.base), head).decode("ascii").strip()
        found = collect(args.repo, base, head)
    except (GitError, OSError) as exc:
        print(f"contribution_check: {show(str(exc) or 'unknown commit')}", file=sys.stderr)
        return 2
    print(render(found, base, head, args.limit))
    return 1 if args.strict and any(found.values()) else 0


if __name__ == "__main__":
    raise SystemExit(main())
