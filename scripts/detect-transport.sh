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

PYTHONPATH="$PLUGIN_ROOT${PYTHONPATH:+:$PYTHONPATH}" \
  exec python3 -B -P -m claude_obsidian.transport_probe "$@"
