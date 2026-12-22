#!/usr/bin/env bash
# Builds the workspace of this case: a fresh vault plus the files in files/.
set -euo pipefail
here="$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
python3 "$here/../../shared/workspace.py" "$here/files"
