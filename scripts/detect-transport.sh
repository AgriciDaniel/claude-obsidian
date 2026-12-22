#!/usr/bin/env bash
# Detect the supported Obsidian CLI and write a normalized transport snapshot.
#
# Thin wrapper over `claude_obsidian.transport_probe` so vault selection,
# bounded CLI probing, and confined atomic publication run in one Python process
# without spawning multiple subshells or swallowing stderr.
#
# Usage:
#   bash scripts/detect-transport.sh [--vault PATH] [--force] [--quiet]
#   bash scripts/detect-transport.sh --peek [--vault PATH]
#   bash scripts/detect-transport.sh [PATH]          # legacy positional vault

set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1

SCRIPT_DIR="${BASH_SOURCE[0]%/*}"
[ "$SCRIPT_DIR" != "${BASH_SOURCE[0]}" ] || SCRIPT_DIR="."
PLUGIN_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

# -I keeps modules of the current folder out: a cloned project may hold a json.py.
# It ignores the PYTHON* variables too, so -B, the path and UTF-8 output are set here.
exec python3 -I -B -c '
import sys

sys.path.insert(0, sys.argv.pop(1))
from claude_obsidian.hook_adapter import force_utf8_stdio
from claude_obsidian.transport_probe import detect_transport_main

force_utf8_stdio()
raise SystemExit(detect_transport_main())
' "$PLUGIN_ROOT" "$@"
