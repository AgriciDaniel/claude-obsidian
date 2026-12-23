#!/usr/bin/env bash
# wiki-lock.sh: thin launcher for deprecated v1 page-lock compatibility.
#
# New workflows use one reviewed claude-obsidian transaction. This launcher
# remains for old integrations that still call acquire/release/list/
# clear-stale/peek in separate processes. All runtime behavior lives in the
# standard-library Python core, shares the canonical vault mutation lock, and
# confines legacy record operations with no-follow directory descriptors.

set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1

SCRIPT_DIR="${BASH_SOURCE[0]%/*}"
[ "$SCRIPT_DIR" != "${BASH_SOURCE[0]}" ] || SCRIPT_DIR="."
PLUGIN_ROOT="$(CDPATH='' cd -- "$SCRIPT_DIR/.." && pwd -P)"

# -I keeps modules of the current folder out: a cloned project may hold a json.py.
# It ignores the PYTHON* variables too, so -B, the path and UTF-8 output are set here.
exec python3 -I -B -c '
import sys

sys.path.insert(0, sys.argv.pop(1))
from claude_obsidian.hook_adapter import force_utf8_stdio
from claude_obsidian.legacy_lock import main

force_utf8_stdio()
raise SystemExit(main())
' "$PLUGIN_ROOT" "$@"
