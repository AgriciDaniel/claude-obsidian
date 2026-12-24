#!/usr/bin/env bash
# Read-only compatibility diagnostic for the legacy address allocator.
#
# Address reservation now belongs exclusively to a reviewed
# claude-obsidian.transaction.v1 operation with address_requests. This helper
# only prints the next observed counter value and never creates locks, counters,
# directories, or files.
#
# Usage:
#   scripts/allocate-address.sh [--vault PATH] [--peek]
#
# Legacy `allocate` and `--rebuild` modes fail closed with migration guidance.
#
# Exit codes: 0 done, 2 wrong arguments, a retired mode or no usable vault,
# 3 the stored counter is damaged.

set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1

PLUGIN_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
EXPLICIT_VAULT=""
MODE="peek"

while [ "$#" -gt 0 ]; do
  case "$1" in
    --vault)
      { [ "$#" -ge 2 ] && [ -n "$2" ]; } || { echo "ERR: --vault requires a path" >&2; exit 2; }
      EXPLICIT_VAULT="$2"
      shift
      ;;
    --vault=*)
      EXPLICIT_VAULT="${1#--vault=}"
      [ -n "$EXPLICIT_VAULT" ] || { echo "ERR: --vault requires a path" >&2; exit 2; }
      ;;
    --peek) MODE="peek" ;;
    allocate|--rebuild) MODE="disabled" ;;
    -h|--help)
      sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *) echo "ERR: unknown argument: $1" >&2; exit 2 ;;
  esac
  shift
done

if [ "$MODE" = "disabled" ]; then
  echo "ERR LEGACY_ALLOCATOR_READ_ONLY: reserve addresses through one reviewed transaction address_requests bundle; direct allocation/rebuild is disabled" >&2
  exit 2
fi

# -I keeps modules of the current folder out: a cloned project may hold a json.py.
# It ignores the PYTHON* variables too, so -B and the path are set here.
python3 -I -B - "$EXPLICIT_VAULT" "$PLUGIN_ROOT" <<'PY'
import re
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[2])
from claude_obsidian.paths import VaultSelectionError, resolve_vault_root, short_system_errors
from claude_obsidian.transaction import TransactionError, read_vault_regular

explicit = sys.argv[1] or None
plugin_root = Path(sys.argv[2])
try:
    root = resolve_vault_root(
        explicit, start=Path.cwd(), plugin_root=plugin_root
    ).root
    raw = read_vault_regular(
        root, ".vault-meta/address-counter.txt", limit=64 * 1024
    )
except (VaultSelectionError, TransactionError) as exc:
    print(f"ERR {exc.code}: {exc}", file=sys.stderr)
    raise SystemExit(2)

if raw is not None:
    try:
        value = raw.decode("ascii").strip()
    except UnicodeDecodeError:
        value = ""
    if not value.isdigit() or not 1 <= int(value) <= 999999:
        print("ERR INVALID_ADDRESS_COUNTER: counter must contain 1..999999", file=sys.stderr)
        raise SystemExit(3)
    print(int(value))
    raise SystemExit(0)

highest = 0
wiki = root / "wiki"
with short_system_errors():
    if wiki.is_dir() and not wiki.is_symlink():
        for page in sorted(wiki.rglob("*.md")):
            if page.is_symlink() or not page.is_file():
                continue
            try:
                page.resolve(strict=True).relative_to(wiki.resolve(strict=True))
                text = page.read_text(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                continue
            lines = text.splitlines()
            if not lines or lines[0].strip() != "---":
                continue
            for line in lines[1:]:
                if line.strip() == "---":
                    break
                match = re.fullmatch(r"address:\s*[cl]-([0-9]{6})\s*", line)
                if match:
                    highest = max(highest, int(match.group(1)))
print(highest + 1)
PY
