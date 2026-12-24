#!/usr/bin/env bash
# Safe, vault-scoped bootstrap for the optional retrieval cache.

set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1
# Python output carries vault paths and page text; emit UTF-8 on any console
# code page (for example Windows cp1252), like the main CLI does.
export PYTHONIOENCODING=utf-8

PLUGIN_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VAULT_INPUT=""
APPLY=false
CHECK=false
NO_LLM=false
ALLOW_EGRESS=false
REBUILD=false
ALLOW_REMOTE_OLLAMA=false

usage() {
  cat <<'EOF'
Usage: scripts/setup-retrieve.sh [--vault PATH] [--check] [--apply]
       [--no-llm|--allow-egress] [--rebuild] [--allow-remote-ollama]

Default is a read-only synthetic-prefix preview. --apply builds vault-scoped
chunks and BM25 state with synthetic prefixes.

Paid prefixes (--allow-egress) and a remote Ollama server
(--allow-remote-ollama) need a person's approval in the middle, so this script
does not run them. With --apply it changes nothing, prints the commands to run
in order, and exits 2.

Exit codes: 0 done, 2 usage error or an approval is needed, 3 a product helper
is missing. Other codes come from contextual-prefix.py, bm25-index.py or
retrieve.py; see their --help.
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --vault)
      { [ "$#" -ge 2 ] && [ -n "$2" ]; } || { echo "ERROR: --vault requires a path" >&2; exit 2; }
      VAULT_INPUT="$2"
      shift
      ;;
    --check) CHECK=true ;;
    --apply) APPLY=true ;;
    --no-llm) NO_LLM=true ;;
    --allow-egress) ALLOW_EGRESS=true ;;
    --rebuild) REBUILD=true ;;
    --allow-remote-ollama) ALLOW_REMOTE_OLLAMA=true ;;
    -h|--help) usage; exit 0 ;;
    *) echo "ERROR: unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
  shift
done

if $NO_LLM && $ALLOW_EGRESS; then
  echo "ERROR: --no-llm and --allow-egress are mutually exclusive" >&2
  exit 2
fi

for helper in contextual-prefix.py bm25-index.py rerank.py retrieve.py; do
  [ -f "$PLUGIN_ROOT/scripts/$helper" ] || {
    echo "ERROR: missing product helper: scripts/$helper" >&2
    exit 3
  }
done

# The commands below name the vault, so its selection is checked here: a project
# config may not send writes to a vault outside that project.
WRITES=false
if $APPLY || $ALLOW_EGRESS || $ALLOW_REMOTE_OLLAMA; then WRITES=true; fi

# -I keeps modules of the current folder out: a cloned project may hold a json.py.
# It ignores the PYTHON* variables too, so -B and the path are set here.
set +e
VAULT="$(python3 -I -B - "$VAULT_INPUT" "$PLUGIN_ROOT" "$WRITES" <<'PY'
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[2])
from claude_obsidian.hook_adapter import force_utf8_stdio
from claude_obsidian.paths import VaultSelectionError, assert_write_selection, resolve_vault_root

force_utf8_stdio()
explicit = sys.argv[1] or None
try:
    selection = resolve_vault_root(
        explicit,
        start=Path.cwd(),
        plugin_root=Path(sys.argv[2]),
    )
    if sys.argv[3] == "true":
        assert_write_selection(selection)
except VaultSelectionError as exc:
    print(f"ERR {exc.code}: {exc}", file=sys.stderr)
    raise SystemExit(2)
print(selection.root)
PY
)"
resolve_status=$?
set -e
[ "$resolve_status" -eq 0 ] || exit "$resolve_status"

python3 -I -B - "$PLUGIN_ROOT" "$VAULT" <<'PY'
import sys

sys.path.insert(0, sys.argv[1])
from claude_obsidian.hook_adapter import force_utf8_stdio
from claude_obsidian.paths import shown_path

force_utf8_stdio()
print(f"Vault: {shown_path(sys.argv[2])}")
PY
echo "Product helpers: $PLUGIN_ROOT/scripts"

if $CHECK; then
  index_path="$VAULT/.vault-meta/bm25/index.json"
  if [ -e "$index_path" ] || [ -L "$index_path" ]; then
    python3 "$PLUGIN_ROOT/scripts/bm25-index.py" --vault "$VAULT" stats
    exit 0
  fi
  echo "READY: retrieval helpers are installed; vault index is not built yet."
  exit 0
fi

# The approved plan restarts only contextual-prefix.py. If this script went on by
# itself, it would build an index from chunks without the approved prefixes.
print_approval_steps() {
  local scripts extra=""
  scripts="$(printf '%q' "$PLUGIN_ROOT/scripts")"
  $REBUILD && extra=" --rebuild"
  echo "Run these commands in order:"
  if $ALLOW_EGRESS; then
    printf '  1. python3 -I %s/contextual-prefix.py --vault %q --all --allow-egress%s\n' \
      "$scripts" "$VAULT" "$extra"
  else
    printf '  1. python3 -I %s/contextual-prefix.py --vault %q --all --local-ollama --ollama-model NAME:TAG --ollama-url URL --allow-remote-ollama%s\n' \
      "$scripts" "$VAULT" "$extra"
  fi
  echo "     It prints a plan and exits 3 with nothing sent. If no page needs a"
  echo "     request, it finishes with exit 0: go to step 3."
  echo "  2. The approval_gate.py run command from that plan, after a person approves."
  printf '  3. python3 %s/bm25-index.py --vault %q build\n' "$scripts" "$VAULT"
}

if $APPLY && { $ALLOW_EGRESS || $ALLOW_REMOTE_OLLAMA; }; then
  {
    echo "Nothing was changed or sent: this run needs a person's approval."
    print_approval_steps
  } >&2
  exit 2
fi

prefix_args=(--vault "$VAULT" --all)
$NO_LLM && prefix_args+=(--no-llm)
$ALLOW_EGRESS && prefix_args+=(--allow-egress)
$REBUILD && prefix_args+=(--rebuild)

if ! $APPLY; then
  python3 "$PLUGIN_ROOT/scripts/contextual-prefix.py" "${prefix_args[@]}" --peek
  if $ALLOW_EGRESS || $ALLOW_REMOTE_OLLAMA; then
    echo "Dry run only."
    print_approval_steps
    exit 0
  fi
  echo "Dry run only. Repeat with --apply to write derived retrieval state."
  exit 0
fi

python3 "$PLUGIN_ROOT/scripts/contextual-prefix.py" "${prefix_args[@]}"
if [ ! -d "$VAULT/.vault-meta/chunks" ]; then
  echo "Retrieval state built with 0 chunks (no indexable wiki pages yet)."
  exit 0
fi
python3 "$PLUGIN_ROOT/scripts/bm25-index.py" --vault "$VAULT" build

doc_count="$(python3 "$PLUGIN_ROOT/scripts/bm25-index.py" --vault "$VAULT" stats | python3 -I -c 'import json, sys; print(int(json.load(sys.stdin)["doc_count"]))')"
if [ "$doc_count" -eq 0 ]; then
  echo "Retrieval state built with 0 chunks (no indexable wiki pages yet)."
  exit 0
fi

python3 "$PLUGIN_ROOT/scripts/retrieve.py" --vault "$VAULT" "wiki" --top 1 --no-rerank >/dev/null
echo "Retrieval state built successfully."
