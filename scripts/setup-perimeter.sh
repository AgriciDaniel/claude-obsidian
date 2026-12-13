#!/usr/bin/env bash
# Opt-in privacy perimeter: local Git hooks that stop accidental commits of
# secrets or user-listed sensitive content in a vault repository.
#
# Usage:
#   bash scripts/setup-perimeter.sh --vault PATH [--air-gap] [--replace-existing]
#   bash scripts/setup-perimeter.sh --vault PATH --apply [--air-gap] [--replace-existing]
#   bash scripts/setup-perimeter.sh --vault PATH --check
#   bash scripts/setup-perimeter.sh --vault PATH --uninstall [--apply]
#
# Without --apply every mode is a read-only preview. --vault is required and
# must be the root of the vault's main worktree; the plugin installation and
# linked worktrees (bare repositories too) are refused. Hooks go to the
# `git rev-parse --git-path hooks` directory, which every worktree shares,
# and read .vault-meta/ in the main worktree for commits in any worktree. An
# existing hook that this script did not write is never replaced unless
# --replace-existing is given; it is then moved to <hook>.pre-perimeter.bak,
# stops running, and is restored by --uninstall.
#
# pre-commit blocks `git commit` when a staged path matches a glob in
# .vault-meta/perimeter-paths.txt, or when an added line matches the built-in
# secrets baseline or a regex in .vault-meta/perimeter-patterns.txt, unless
# the matched text matches .vault-meta/perimeter-whitelist.txt. Matched values
# are never printed. An invalid regex blocks the commit instead of being
# skipped. pre-push blocks every push while .vault-meta/perimeter-airgap
# exists (--air-gap creates it).
#
# This is a guard rail, not a security boundary: `git commit --no-verify`,
# `git push --no-verify`, a core.hooksPath set to another directory, and
# commits Git creates without running pre-commit (merges, rebases,
# cherry-picks, plumbing such as commit-tree, including claude-obsidian's own
# checkpoint commits) bypass it.
#
# Exit codes: 0 success, 1 --check found invalid configuration, 2 usage or
# vault selection error (including no Python 3 on PATH), 3 Git repository
# problem, 4 refused to change files.

set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1

PLUGIN_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MARKER="managed-by: claude-obsidian setup-perimeter"
HOOK_NAMES="pre-commit pre-push"
BACKUP_SUFFIX=".pre-perimeter.bak"

VAULT_INPUT=""
APPLY=false
CHECK=false
UNINSTALL=false
AIR_GAP=false
REPLACE_EXISTING=false

usage() {
  sed -n '2,36p' "$0" | sed 's/^# \{0,1\}//'
}

fail_usage() {
  echo "ERROR: $*" >&2
  usage >&2
  exit 2
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    (--vault)
      [ "$#" -ge 2 ] || fail_usage "--vault requires a path"
      [ -z "$VAULT_INPUT" ] || fail_usage "--vault may be specified only once"
      VAULT_INPUT="$2"
      shift
      ;;
    (--apply) APPLY=true ;;
    (--check) CHECK=true ;;
    (--uninstall) UNINSTALL=true ;;
    (--air-gap) AIR_GAP=true ;;
    (--replace-existing) REPLACE_EXISTING=true ;;
    (-h|--help) usage; exit 0 ;;
    (*) fail_usage "unknown argument: $1" ;;
  esac
  shift
done

[ -n "$VAULT_INPUT" ] || fail_usage "--vault PATH is required"
if $CHECK && { $APPLY || $UNINSTALL || $AIR_GAP || $REPLACE_EXISTING; }; then
  fail_usage "--check cannot be combined with other modes or options"
fi
if $UNINSTALL && { $AIR_GAP || $REPLACE_EXISTING; }; then
  fail_usage "--uninstall cannot be combined with --air-gap or --replace-existing"
fi

# ── Vault selection: explicit, existing, never the plugin tree ─────────────
if ! command -v python3 >/dev/null 2>&1; then
  echo "ERROR: python3 is required to resolve the vault path and was not found on PATH" >&2
  exit 2
fi
# Python source and the shared shell library are read into variables with
# `read -d ''` instead of a here-document inside a command substitution:
# bash before 4.0 (macOS /bin/bash 3.2) ends a command substitution at the
# first unbalanced `)`, including a case pattern's `)` in a here-document.
# For the same reason every case pattern here is written as `(pattern)`.
IFS= read -r -d '' RESOLVE_VAULT_PY <<'PY' || true
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[2])
from claude_obsidian.paths import VaultSelectionError, resolve_vault_root

try:
    selection = resolve_vault_root(
        sys.argv[1],
        start=Path.cwd(),
        environ={},
        plugin_root=Path(sys.argv[2]),
    )
except VaultSelectionError as exc:
    print(f"ERROR {exc.code}: {exc}", file=sys.stderr)
    raise SystemExit(2)
print(selection.root)
PY
set +e
VAULT="$(python3 -I -B -c "$RESOLVE_VAULT_PY" "$VAULT_INPUT" "$PLUGIN_ROOT")"
resolve_status=$?
set -e
[ "$resolve_status" -eq 0 ] || exit 2
case "$VAULT" in
  (*$'\n'*|*$'\r'*) echo "ERROR: vault path contains a line break" >&2; exit 2 ;;
esac

vgit() {
  env -u GIT_DIR -u GIT_WORK_TREE -u GIT_COMMON_DIR -u GIT_INDEX_FILE \
    git -C "$VAULT" "$@"
}

command -v git >/dev/null 2>&1 || { echo "ERROR: git is not installed" >&2; exit 3; }
if ! top="$(vgit rev-parse --show-toplevel 2>/dev/null)" || [ -z "$top" ]; then
  echo "ERROR: $VAULT is not inside a Git work tree; the perimeter needs Git hooks" >&2
  exit 3
fi
if [ "$(cd "$top" && pwd -P)" != "$(cd "$VAULT" && pwd -P)" ]; then
  echo "ERROR: the vault must be the root of its Git repository (repository root: $top)" >&2
  exit 3
fi

HOOKS_PATH_SETTING="$(vgit config --get core.hooksPath 2>/dev/null || true)"
COMMON_DIR="$(vgit rev-parse --git-common-dir)"
case "$COMMON_DIR" in
  (/*) ;;
  (*) COMMON_DIR="$VAULT/$COMMON_DIR" ;;
esac

# The hooks are shared by every worktree but record one configuration
# directory. Recording a linked worktree's .vault-meta/ would break every
# commit in the main worktree once that linked worktree is removed, so only
# the main worktree is accepted.
GIT_DIR_REAL="$(cd "$(vgit rev-parse --absolute-git-dir)" && pwd -P)"
COMMON_DIR_REAL="$(cd "$COMMON_DIR" && pwd -P)"
if [ "$GIT_DIR_REAL" != "$COMMON_DIR_REAL" ]; then
  common_is_bare="$(env -u GIT_DIR -u GIT_WORK_TREE -u GIT_COMMON_DIR -u GIT_INDEX_FILE \
    git --git-dir="$COMMON_DIR_REAL" rev-parse --is-bare-repository 2>/dev/null || true)"
  if [ "$common_is_bare" = "true" ]; then
    # A bare repository has no main worktree with a .vault-meta/ to record.
    echo "ERROR: $VAULT is a linked worktree of the bare repository $COMMON_DIR_REAL." >&2
    echo "This layout is not supported: the shared hooks need a main worktree that" >&2
    echo "holds .vault-meta/. Use a vault that is a normal (non-bare) clone." >&2
    exit 3
  fi
  main_worktree="$(vgit worktree list --porcelain 2>/dev/null | sed -n '1s/^worktree //p')"
  echo "ERROR: $VAULT is a linked worktree. The hooks are shared by every worktree" >&2
  echo "and read their configuration from the main worktree's .vault-meta/, so" >&2
  echo "run this script on the main worktree instead: --vault ${main_worktree:-<main worktree>}" >&2
  exit 3
fi
# core.hooksPath that resolves to the default hooks directory (for example
# .git/hooks) changes nothing, so it is treated as unset. A relative value is
# relative to the work tree root, where Git runs hooks.
HOOKS_PATH_IS_DEFAULT=false
if [ -n "$HOOKS_PATH_SETTING" ]; then
  hooks_path_resolved="$(vgit config --path --get core.hooksPath 2>/dev/null || true)"
  case "$hooks_path_resolved" in
    (/*) ;;
    (*) hooks_path_resolved="$VAULT/$hooks_path_resolved" ;;
  esac
  if [ -d "$hooks_path_resolved" ] && [ -d "$COMMON_DIR/hooks" ] &&
    [ "$(cd "$hooks_path_resolved" && pwd -P)" = "$(cd "$COMMON_DIR/hooks" && pwd -P)" ]; then
    HOOKS_PATH_IS_DEFAULT=true
  fi
fi
if [ -n "$HOOKS_PATH_SETTING" ]; then
  # Git ignores the default hooks directory while core.hooksPath is set
  # elsewhere; when it names that directory the hooks go there too.
  HOOKS="$COMMON_DIR/hooks"
else
  HOOKS="$(vgit rev-parse --git-path hooks)"
  case "$HOOKS" in
    (/*) ;;
    (*) HOOKS="$VAULT/$HOOKS" ;;
  esac
fi
CONFIG_DIR="$VAULT/.vault-meta"
PATHS_FILE="$CONFIG_DIR/perimeter-paths.txt"
PATTERNS_FILE="$CONFIG_DIR/perimeter-patterns.txt"
WHITELIST_FILE="$CONFIG_DIR/perimeter-whitelist.txt"
AIRGAP_FILE="$CONFIG_DIR/perimeter-airgap"

# Configuration parsing and validation shared verbatim by this installer and
# the generated pre-commit hook, so both judge a config file identically.
IFS= read -r -d '' PERIMETER_LIB <<'LIB' || true
PERIMETER_TAB="$(printf '\t')"

# Print "LINE<TAB>ENTRY" for each non-blank, non-comment line of a config
# file. Leading/trailing whitespace and a trailing CR are ignored; a line whose
# first non-blank character is # is a comment. A missing file has no entries.
perimeter_entries() {
  [ -f "$1" ] || return 0
  local number=0 line
  while IFS= read -r line || [ -n "$line" ]; do
    number=$((number + 1))
    line="${line%$'\r'}"
    line="${line#"${line%%[![:space:]]*}"}"
    line="${line%"${line##*[![:space:]]}"}"
    case "$line" in
      (''|'#'*) continue ;;
    esac
    printf '%s\t%s\n' "$number" "$line"
  done < "$1"
}

# True when grep -E on this system accepts the expression (exit 0 or 1).
perimeter_valid_ere() {
  local status=0
  printf 'x\n' | LC_ALL=C grep -a -E -e "$1" >/dev/null 2>&1 || status=$?
  [ "$status" -le 1 ]
}

# True when the expression matches the empty string, and so every text.
perimeter_matches_empty() {
  printf '\n' | LC_ALL=C grep -a -q -E -e "$1" >/dev/null 2>&1
}

# True when the expression matches one of the one-character probes x, 0 or
# A, as ., .+ or [[:print:]] do, and so almost any text.
perimeter_matches_probe() {
  printf 'x\n0\nA\n' | LC_ALL=C grep -a -q -E -e "$1" >/dev/null 2>&1
}

# A config file may be missing (no entries) but not unreadable.
perimeter_readable_or_missing() {
  if [ -e "$1" ] && { [ ! -f "$1" ] || [ ! -r "$1" ]; }; then
    printf 'perimeter: %s is not a readable regular file\n' "$1" >&2
    return 1
  fi
}

# perimeter_validate_config PATHS PATTERNS WHITELIST
# PATHS holds shell globs, so it is only checked for readability. PATTERNS
# and WHITELIST hold regexes: every line that grep -E rejects, and every
# whitelist line that matches empty text or a one-character probe (it would
# accept every or almost every match), is reported by file and line number,
# never by value.
perimeter_validate_config() {
  local bad=0 file number entry
  perimeter_readable_or_missing "$1" || bad=1
  for file in "$2" "$3"; do
    perimeter_readable_or_missing "$file" || { bad=1; continue; }
    while IFS="$PERIMETER_TAB" read -r number entry; do
      if ! perimeter_valid_ere "$entry"; then
        printf 'perimeter: %s line %s is not a valid extended regular expression for this grep\n' \
          "$file" "$number" >&2
        bad=1
      elif [ "$file" = "$3" ] && perimeter_matches_empty "$entry"; then
        printf 'perimeter: %s line %s matches empty text, so it would accept every match; make it specific\n' \
          "$file" "$number" >&2
        bad=1
      elif [ "$file" = "$3" ] && perimeter_matches_probe "$entry"; then
        printf 'perimeter: %s line %s matches a one-character text (x, 0 or A), so it would accept almost every match; make it specific, for example anchored with ^ and $\n' \
          "$file" "$number" >&2
        bad=1
      fi
    done < <(perimeter_entries "$file")
  done
  return "$bad"
}
LIB
eval "$PERIMETER_LIB"

# A hook is managed only when its second line is exactly the marker line
# this script writes, not when the marker text appears anywhere in it.
is_managed() {
  local line version
  [ -f "$1" ] && [ ! -L "$1" ] || return 1
  line="$(sed -n '2p' "$1")" || return 1
  version="${line#"# $MARKER v"}"
  [ "$version" != "$line" ] && [ -n "$version" ] || return 1
  case "$version" in
    (*[!0-9]*) return 1 ;;
  esac
}

exists() {
  [ -e "$1" ] || [ -L "$1" ]
}

hook_state() {
  if is_managed "$1"; then
    echo "managed"
  elif exists "$1"; then
    echo "unmanaged (left untouched)"
  else
    echo "absent"
  fi
}

count_entries() {
  perimeter_entries "$1" | wc -l | tr -d ' '
}

shell_quote() {
  printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"
}

render_pre_commit() {
  printf '#!/usr/bin/env bash\n'
  printf '# %s v2\n' "$MARKER"
  printf 'PERIMETER_CONFIG_DIR=%s\n' "$(shell_quote "$CONFIG_DIR")"
  printf '%s\n' "$PERIMETER_LIB"
  cat <<'HOOK'
# Privacy perimeter pre-commit hook written by scripts/setup-perimeter.sh.
# A guard rail for `git commit`, not a security boundary: --no-verify,
# core.hooksPath, and commits made without pre-commit bypass it.
set -u
LC_ALL=C
export LC_ALL

PATHS_FILE="$PERIMETER_CONFIG_DIR/perimeter-paths.txt"
PATTERNS_FILE="$PERIMETER_CONFIG_DIR/perimeter-patterns.txt"
WHITELIST_FILE="$PERIMETER_CONFIG_DIR/perimeter-whitelist.txt"
REPORT_LIMIT=10
blocked=0
scratch=""

cleanup() {
  if [ -n "$scratch" ]; then
    rm -rf "$scratch"
  fi
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

say() {
  printf '%s\n' "$*" >&2
}

# Display a path or location without control characters.
printable() {
  printf '%s' "$1" | tr -c '[:print:]' '?'
}

fail_closed() {
  say "perimeter: $*"
  say "perimeter: commit blocked because the check could not run safely."
  say "perimeter: fix the problem above, or bypass this one commit with: git commit --no-verify"
  exit 1
}

# Baseline secret patterns, always active. POSIX ERE only (no \b, no -P,
# no {n} in awk), so GNU and BSD grep and awk read them alike.
BASELINE_NAMES="private-key-block aws-access-key-id github-token stripe-key slack-token google-api-key bearer-token url-credentials credential-assignment"
# Candidate key names: an identifier containing pass, pwd, api key, secret or
# token in any case, such as GITHUB_TOKEN, apiKey, DB_PASS or
# aws_secret_access_key. credential_values then decides whether the key and
# the value really look like a credential.
CREDENTIAL_KEY='[A-Za-z0-9_-]*([Pp][Aa][Ss][Ss]|[Pp][Ww][Dd]|[Aa][Pp][Ii][ _-]?[Kk][Ee][Yy]|[Ss][Ee][Cc][Rr][Ee][Tt]|[Tt][Oo][Kk][Ee][Nn])[A-Za-z0-9_-]*'
# Double quote, single quote and backtick.
CREDENTIAL_QUOTES="\"'\`"
baseline_regex() {
  case "$1" in
    (private-key-block) printf '%s' 'BEGIN [A-Z ]*PRIVATE KEY' ;;
    (aws-access-key-id) printf '%s' 'A(KIA|SIA)[0-9A-Z]{16}' ;;
    (github-token) printf '%s' '(gh[oprsu]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{22,})' ;;
    (stripe-key) printf '%s' '[rs]k_(live|test)_[A-Za-z0-9]{16,}' ;;
    (slack-token) printf '%s' 'xox[abeoprs]-[A-Za-z0-9-]{10,}' ;;
    (google-api-key) printf '%s' 'AIza[0-9A-Za-z_-]{35}' ;;
    (bearer-token) printf '%s' '[Bb][Ee][Aa][Rr][Ee][Rr][[:space:]]+[A-Za-z0-9._~+/=-]{20,}' ;;
    (url-credentials) printf '%s' '://[^/:@[:space:]]+:[^/@[:space:]]+@' ;;
    (credential-assignment)
      # Key, optional closing quote or Markdown bold, : = or =>, optional
      # opening quote, then the whole value up to a space or quote. The
      # match spans the full value so whitelist anchors see all of it.
      printf '%s' "${CREDENTIAL_KEY}[${CREDENTIAL_QUOTES}*]*[[:space:]]*(=>|:|=)[*]*[[:space:]]*[${CREDENTIAL_QUOTES}]?[^[:space:]${CREDENTIAL_QUOTES}]+"
      ;;
  esac
}

# Name of a function that drops matches a baseline pattern should not
# report, or nothing.
baseline_filter() {
  case "$1" in
    (credential-assignment) printf '%s' credential_values ;;
  esac
}

# Keep only credential-assignment matches whose key and value both look like
# a credential. Input and output lines are grep -n -o rows, "NUMBER:MATCH".
#
# Key: after the keyword (password, passwd, pass, pwd, api key, secret,
# token) there is nothing, a plural s or digits (TOKEN2, access_tokens), or a
# suffix containing a credential word (key, id, secret, token, pass,
# password, passwd, pwd, value), as in aws_secret_access_key or secretkey.
# Other suffixes are settings, not credentials: token_model, token_expiry,
# password_manager, secret_santa, tokenizer, secretary. pass and pwd must
# start a word, so bypass and compass are not keys.
#
# Value: at least 6 characters, containing one of _ + / = @ # $ % & * ~ ^ or
# both a letter and a digit, and not one of: a variable reference ($...), a
# placeholder (<...>), a wiki link or list ([...), an http or https URL, code
# (contains "(", or a dotted identifier such as settings.API_KEY or
# self._secret), an email address, an ISO date, or a file path (/..., ./...,
# ../..., ~/...). That drops prose and settings such as "secret:
# consistency.", "max token: 4096", "token = None" or "password: true".
credential_values() {
  awk -v sq="'" -v bt='`' '
    function credential_word(w) {
      return w == "key" || w == "keys" || w == "id" || w == "ids" ||
        w == "secret" || w == "secrets" || w == "token" || w == "tokens" ||
        w == "pass" || w == "password" || w == "passwords" ||
        w == "passwd" || w == "pwd" || w == "value" || w == "values"
    }
    function suffix_ok(s,   bare, spaced, previous, c, i, n, words) {
      bare = s
      sub(/^[_-]+/, "", bare)
      if (bare ~ /^[sS]?[0-9]*$/) return 1
      spaced = ""
      previous = ""
      for (i = 1; i <= length(s); i++) {
        c = substr(s, i, 1)
        if (c ~ /[A-Z]/ && previous ~ /[a-z0-9]/) spaced = spaced " "
        if (c ~ /[A-Za-z]/) spaced = spaced c
        else spaced = spaced " "
        previous = c
      }
      n = split(tolower(spaced), words, " ")
      for (i = 1; i <= n; i++) if (credential_word(words[i])) return 1
      return 0
    }
    function key_ok(k,   lower, i, kw, size) {
      lower = tolower(k)
      for (i = 1; i <= length(lower); i++) {
        kw = ""
        if (substr(lower, i, 8) == "password") kw = "password"
        else if (substr(lower, i, 6) == "passwd") kw = "passwd"
        else if (substr(lower, i, 6) == "secret") kw = "secret"
        else if (substr(lower, i, 5) == "token") kw = "token"
        else if (substr(lower, i, 6) == "apikey") kw = "apikey"
        else if (substr(lower, i, 7) ~ /^api[ _-]key$/) kw = "api_key"
        else if (substr(lower, i, 4) == "pass") kw = "pass"
        else if (substr(lower, i, 3) == "pwd") kw = "pwd"
        if (kw == "") continue
        size = length(kw)
        if ((kw == "pass" || kw == "pwd") && i > 1 &&
            substr(k, i - 1, 1) ~ /[a-z]/ && substr(k, i, 1) ~ /[a-z]/) continue
        if (suffix_ok(substr(k, i + size))) return 1
      }
      return 0
    }
    function value_ok(v,   first, lower, i) {
      if (length(v) < 6) return 0
      first = substr(v, 1, 1)
      if (first == "$" || first == "<" || first == "[") return 0
      lower = tolower(v)
      if (substr(lower, 1, 7) == "http://" || substr(lower, 1, 8) == "https://") return 0
      if (index(v, "(") > 0) return 0
      if (v ~ /^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)+[,;]?$/) return 0
      if (v ~ /^[^@]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z][A-Za-z]+[,;.]?$/) return 0
      if (v ~ /^[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]([Tt][0-9:.]+)?([Zz]|[+-][0-9:]+)?[,;]?$/) return 0
      if (first == "/" || substr(v, 1, 2) == "./" || substr(v, 1, 3) == "../" || substr(v, 1, 2) == "~/") return 0
      for (i = 1; i <= length(v); i++) {
        if (index("_+/=@#$%&*~^", substr(v, i, 1)) > 0) return 1
      }
      return v ~ /[0-9]/ && v ~ /[A-Za-z]/
    }
    {
      text = substr($0, index($0, ":") + 1)
      if (!match(text, /[:=]/)) next
      key = substr(text, 1, RSTART - 1)
      separator = substr(text, RSTART, 1)
      value = substr(text, RSTART + 1)
      if (separator == "=" && substr(value, 1, 1) == ">") value = substr(value, 2)
      while (value != "" && index("* \t", substr(value, 1, 1)) > 0) value = substr(value, 2)
      first = substr(value, 1, 1)
      if (first == "\"" || first == sq || first == bt) value = substr(value, 2)
      while (key != "" && index("* \t\"" sq bt, substr(key, length(key), 1)) > 0) {
        key = substr(key, 1, length(key) - 1)
      }
      if (key_ok(key) && value_ok(value)) print
    }
  '
}
check_paths() {
  local path number glob
  git diff --cached --name-only -z --no-renames --diff-filter=d > "$scratch/staged" \
    || fail_closed "cannot list staged paths"
  perimeter_entries "$PATHS_FILE" > "$scratch/globs" \
    || fail_closed "cannot read perimeter-paths.txt"
  [ -s "$scratch/globs" ] || return 0
  while IFS= read -r -d '' path; do
    while IFS="$PERIMETER_TAB" read -r number glob; do
      # The glob is intentionally unquoted: config lines are shell globs.
      # shellcheck disable=SC2254
      case "$path" in
        ($glob)
          say "BLOCK: staged path $(printable "$path") matches perimeter-paths.txt line $number"
          blocked=1
          break
          ;;
      esac
    done < "$scratch/globs"
  done < "$scratch/staged"
}

# Split the staged diff into two parallel files: "path:line" locations and
# the added text, one added line per row. --text keeps a .gitattributes
# "binary" or "-diff" entry from hiding content from the scan.
extract_added_lines() {
  git diff --cached --text --no-color --no-ext-diff --no-textconv --no-renames \
    --diff-filter=d -U0 --src-prefix=a/ --dst-prefix=b/ > "$scratch/diff" \
    || fail_closed "cannot read the staged diff"
  : > "$scratch/locs"
  : > "$scratch/text"
  awk -v locs="$scratch/locs" -v text="$scratch/text" '
    BEGIN { header = 0; file = ""; line = 0 }
    substr($0, 1, 11) == "diff --git " { header = 1; file = ""; next }
    header == 1 && substr($0, 1, 4) == "+++ " {
      name = substr($0, 5)
      # Git appends a tab to names that contain spaces.
      sub(/\t$/, "", name)
      if (substr(name, 1, 1) == "\"") {
        name = substr(name, 2)
        if (substr(name, length(name), 1) == "\"") name = substr(name, 1, length(name) - 1)
      }
      if (substr(name, 1, 2) == "b/") name = substr(name, 3)
      file = name
      next
    }
    substr($0, 1, 3) == "@@ " {
      header = 0
      split($0, part, " ")
      start = part[3]
      sub(/^\+/, "", start)
      sub(/,.*$/, "", start)
      line = start + 0
      next
    }
    header == 1 || file == "" { next }
    substr($0, 1, 1) == "+" {
      print file ":" line > locs
      print substr($0, 2) > text
      line++
      next
    }
    substr($0, 1, 1) == " " { line++; next }
    END { close(locs); close(text) }
  ' "$scratch/diff" || fail_closed "cannot parse the staged diff"
}

# scan_pattern NAME REGEX [FILTER]
# Every step is checked: a step that fails blocks the commit instead of
# reading as "no match".
scan_pattern() {
  local name="$1" regex="$2" filter="${3:-}" status=0 count
  LC_ALL=C grep -a -n -o -E -e "$regex" "$scratch/text" > "$scratch/hits" 2>/dev/null || status=$?
  if [ "$status" -eq 1 ]; then
    return 0
  elif [ "$status" -ne 0 ]; then
    fail_closed "grep could not evaluate $name (exit $status)"
  fi
  if [ -n "$filter" ]; then
    "$filter" < "$scratch/hits" > "$scratch/filtered" \
      || fail_closed "cannot filter the matches of $name"
    mv -f "$scratch/filtered" "$scratch/hits" \
      || fail_closed "cannot filter the matches of $name"
  fi
  [ -s "$scratch/hits" ] || return 0
  cut -d: -f1 "$scratch/hits" > "$scratch/numbers" \
    || fail_closed "cannot process the matches of $name"
  if [ -s "$scratch/whitelist" ]; then
    cut -d: -f2- "$scratch/hits" > "$scratch/tokens" \
      || fail_closed "cannot process the matches of $name"
    status=0
    LC_ALL=C grep -a -n -v -E -f "$scratch/whitelist" "$scratch/tokens" > "$scratch/kept" 2>/dev/null \
      || status=$?
    if [ "$status" -eq 1 ]; then
      return 0
    elif [ "$status" -ne 0 ]; then
      fail_closed "grep could not evaluate perimeter-whitelist.txt (exit $status)"
    fi
    cut -d: -f1 "$scratch/kept" > "$scratch/kept-index" \
      || fail_closed "cannot apply perimeter-whitelist.txt to $name"
    awk 'NR == FNR { keep[$1] = 1; next } (FNR in keep)' \
      "$scratch/kept-index" "$scratch/numbers" > "$scratch/kept-numbers" \
      || fail_closed "cannot apply perimeter-whitelist.txt to $name"
  else
    cp "$scratch/numbers" "$scratch/kept-numbers" \
      || fail_closed "cannot process the matches of $name"
  fi
  awk 'NR == FNR { want[$1] = 1; next } (FNR in want)' \
    "$scratch/kept-numbers" "$scratch/locs" > "$scratch/where" \
    || fail_closed "cannot locate the matches of $name"
  count="$(wc -l < "$scratch/where")" || fail_closed "cannot count the matches of $name"
  count="${count//[[:space:]]/}"
  case "$count" in
    (''|*[!0-9]*) fail_closed "cannot count the matches of $name" ;;
  esac
  [ "$count" -gt 0 ] || return 0
  blocked=1
  say "BLOCK: $name matched $count added line(s):"
  head -n "$REPORT_LIMIT" "$scratch/where" | while IFS= read -r location; do
    say "    $(printable "$location")"
  done
  if [ "$count" -gt "$REPORT_LIMIT" ]; then
    say "    ... and $((count - REPORT_LIMIT)) more"
  fi
}

check_content() {
  local name number regex
  extract_added_lines
  [ -s "$scratch/text" ] || return 0
  perimeter_entries "$WHITELIST_FILE" > "$scratch/whitelist-entries" \
    || fail_closed "cannot read perimeter-whitelist.txt"
  cut -f2- "$scratch/whitelist-entries" > "$scratch/whitelist" \
    || fail_closed "cannot read perimeter-whitelist.txt"
  for name in $BASELINE_NAMES; do
    scan_pattern "baseline $name" "$(baseline_regex "$name")" "$(baseline_filter "$name")"
  done
  perimeter_entries "$PATTERNS_FILE" > "$scratch/patterns" \
    || fail_closed "cannot read perimeter-patterns.txt"
  while IFS="$PERIMETER_TAB" read -r number regex; do
    scan_pattern "perimeter-patterns.txt line $number" "$regex"
  done < "$scratch/patterns"
}

[ -d "$PERIMETER_CONFIG_DIR" ] || fail_closed \
  "configuration directory not found: $(printable "$PERIMETER_CONFIG_DIR"). Re-run scripts/setup-perimeter.sh --vault PATH --apply, or --uninstall --apply"
perimeter_validate_config "$PATHS_FILE" "$PATTERNS_FILE" "$WHITELIST_FILE" \
  || fail_closed "invalid perimeter configuration"
git_dir="$(git rev-parse --absolute-git-dir 2>/dev/null)" || fail_closed "cannot locate the Git directory"
scratch="$(mktemp -d "$git_dir/perimeter-scan.XXXXXX")" || fail_closed "cannot create a scratch directory"

check_paths
check_content

if [ "$blocked" -ne 0 ]; then
  say ""
  say "Commit blocked by the privacy perimeter. Matched values are not printed."
  say "Remove or redact the flagged content, or adjust .vault-meta/perimeter-*.txt"
  say "(perimeter-whitelist.txt accepts known false positives)."
  say "To bypass this one commit on purpose: git commit --no-verify"
  exit 1
fi
exit 0
HOOK
}

render_pre_push() {
  printf '#!/usr/bin/env bash\n'
  printf '# %s v2\n' "$MARKER"
  printf 'PERIMETER_CONFIG_DIR=%s\n' "$(shell_quote "$CONFIG_DIR")"
  cat <<'HOOK'
# Privacy perimeter air-gap guard written by scripts/setup-perimeter.sh.
if [ ! -d "$PERIMETER_CONFIG_DIR" ]; then
  echo "perimeter: configuration directory not found; push blocked (fail closed)." >&2
  echo "perimeter: re-run scripts/setup-perimeter.sh --vault PATH --apply, or bypass once with git push --no-verify" >&2
  exit 1
fi
if [ -e "$PERIMETER_CONFIG_DIR/perimeter-airgap" ]; then
  echo "AIR-GAP: push blocked. This vault is marked air-gapped." >&2
  echo "  Push once on purpose:  git push --no-verify ..." >&2
  echo "  Disable:               delete .vault-meta/perimeter-airgap" >&2
  exit 1
fi
exit 0
HOOK
}

seed_paths() {
  cat <<'EOF'
# perimeter-paths.txt: staged paths that must never be committed.
# One shell glob per line, matched against the repository-relative path.
# `*` also matches `/`. Lines starting with # are comments; write [#] to
# match a path that starts with #, for example [#]private/*
# Examples (remove the leading "# " to enable):
# private/*
# journal/*
# */secrets/*
# *.sqlite
EOF
}

seed_patterns() {
  cat <<'EOF'
# perimeter-patterns.txt: extended regular expressions (grep -E) checked
# against every added line of a commit. One per line; # starts a comment line.
# A built-in secrets baseline (private key blocks, AWS, GitHub, Stripe,
# Slack and Google key formats, bearer tokens, passwords in URLs, and
# password/api_key/secret/token assignments with a secret-looking value) is
# always active.
# Use POSIX classes such as [0-9] and [[:space:]]; GNU extensions like \b
# and \s are not portable to BSD and macOS grep.
# An invalid line blocks every commit until it is fixed.
# Examples (remove the leading "# " to enable):
# US Social Security number:
# [0-9]{3}-[0-9]{2}-[0-9]{4}
# Spanish DNI (8 digits and a letter):
# [0-9]{8}[A-Za-z]
EOF
}

seed_whitelist() {
  cat <<'EOF'
# perimeter-whitelist.txt: known false positives. Each line is an extended
# regular expression matched against the text that a pattern matched (not
# the whole line). Anchor it with ^ and $ to accept one exact value. For the
# baseline credential check the matched text runs from the key name to the
# end of the value, for example: api_key = example-not-a-secret-1
# An entry that matches empty text (such as x*) or a single character such
# as x, 0 or A (such as . or .+) is rejected, because it would accept every
# or almost every match.
# Examples (remove the leading "# " to enable):
# ^12345678Z$
# ^api_key = example-not-a-secret-1$
EOF
}

write_file_atomically() {
  # write_file_atomically TARGET MODE RENDER_FUNCTION
  local target="$1" mode="$2" render="$3" temporary
  temporary="$(mktemp "$(dirname "$target")/.perimeter.XXXXXX")"
  if ! "$render" > "$temporary" || ! chmod "$mode" "$temporary" || ! mv -f "$temporary" "$target"; then
    rm -f "$temporary"
    echo "ERROR: cannot write $target" >&2
    exit 4
  fi
}

echo "Vault: $VAULT"
echo "Hooks: $HOOKS"

# ── --check: read-only status ─────────────────────────────────────────────
if $CHECK; then
  if $HOOKS_PATH_IS_DEFAULT; then
    echo "core.hooksPath: $HOOKS_PATH_SETTING (the default hooks directory; Git runs hooks from $HOOKS)"
  elif [ -n "$HOOKS_PATH_SETTING" ]; then
    echo "core.hooksPath: $HOOKS_PATH_SETTING (Git does not run hooks from $HOOKS)"
  else
    echo "core.hooksPath: not set"
  fi
  for hook in $HOOK_NAMES; do
    printf '%-12s %s\n' "$hook:" "$(hook_state "$HOOKS/$hook")"
    if exists "$HOOKS/$hook$BACKUP_SUFFIX"; then
      printf '%-12s %s\n' "" "backup present: $hook$BACKUP_SUFFIX"
    fi
  done
  if exists "$AIRGAP_FILE"; then
    echo "air-gap:     enabled (pushes blocked)"
  else
    echo "air-gap:     disabled"
  fi
  for file in "$PATHS_FILE" "$PATTERNS_FILE" "$WHITELIST_FILE"; do
    if [ -f "$file" ]; then
      echo "config:      $(basename "$file") ($(count_entries "$file") active entries)"
    else
      echo "config:      $(basename "$file") (missing; no entries)"
    fi
  done
  if perimeter_validate_config "$PATHS_FILE" "$PATTERNS_FILE" "$WHITELIST_FILE"; then
    echo "validation:  ok"
    exit 0
  fi
  echo "validation:  FAILED (the pre-commit hook blocks every commit until this is fixed)"
  exit 1
fi

# ── --uninstall ──────────────────────────────────────────────────────────
if $UNINSTALL; then
  for hook in $HOOK_NAMES; do
    target="$HOOKS/$hook"
    backup="$target$BACKUP_SUFFIX"
    if is_managed "$target"; then
      if $APPLY; then
        rm -f "$target"
        echo "removed: $hook"
      else
        echo "would remove: $hook"
      fi
      if exists "$backup"; then
        if $APPLY; then
          mv "$backup" "$target"
          echo "restored: $hook$BACKUP_SUFFIX -> $hook"
        else
          echo "would restore: $hook$BACKUP_SUFFIX -> $hook"
        fi
      fi
    elif exists "$target"; then
      echo "skip: $hook is not managed by the perimeter; left untouched"
      if exists "$backup"; then
        echo "note: $hook$BACKUP_SUFFIX was left in place"
      fi
    elif exists "$backup"; then
      if $APPLY; then
        mv "$backup" "$target"
        echo "restored: $hook$BACKUP_SUFFIX -> $hook"
      else
        echo "would restore: $hook$BACKUP_SUFFIX -> $hook"
      fi
    else
      echo "skip: $hook is absent"
    fi
  done
  echo "Configuration under .vault-meta/ (perimeter-*.txt, perimeter-airgap) is kept."
  if ! $APPLY; then
    echo "Dry run only. Repeat with --uninstall --apply to remove the hooks."
  fi
  exit 0
fi

# ── Install (preview by default) ─────────────────────────────────────────
if [ -n "$HOOKS_PATH_SETTING" ] && ! $HOOKS_PATH_IS_DEFAULT; then
  echo "ERROR: core.hooksPath is set to '$HOOKS_PATH_SETTING', so Git would never run hooks" >&2
  echo "installed in $HOOKS. Add the perimeter to the tool that manages core.hooksPath, or" >&2
  echo "unset it first. Nothing was written." >&2
  exit 3
fi

refused=false
for hook in $HOOK_NAMES; do
  target="$HOOKS/$hook"
  backup="$target$BACKUP_SUFFIX"
  if exists "$target" && ! is_managed "$target"; then
    if ! $REPLACE_EXISTING; then
      echo "REFUSED: $target exists and was not written by this script." >&2
      echo "  Re-run with --replace-existing to move it to $hook$BACKUP_SUFFIX (it stops" >&2
      echo "  running until --uninstall restores it), or merge the checks by hand." >&2
      refused=true
    elif exists "$backup"; then
      echo "REFUSED: $backup already exists; resolve it before replacing $hook." >&2
      refused=true
    fi
  fi
done
if ! perimeter_validate_config "$PATHS_FILE" "$PATTERNS_FILE" "$WHITELIST_FILE"; then
  echo "REFUSED: fix the configuration lines named above first." >&2
  refused=true
fi
if $refused; then
  echo "Nothing was written." >&2
  exit 4
fi

for hook in $HOOK_NAMES; do
  target="$HOOKS/$hook"
  if is_managed "$target"; then
    action="update managed hook"
  elif exists "$target"; then
    action="move existing hook to $hook$BACKUP_SUFFIX, then install"
  else
    action="install"
  fi
  if $APPLY; then
    mkdir -p "$HOOKS"
    if exists "$target" && ! is_managed "$target"; then
      mv "$target" "$target$BACKUP_SUFFIX"
      echo "backed up: $hook -> $hook$BACKUP_SUFFIX"
    fi
    write_file_atomically "$target" 755 "render_${hook//-/_}"
    echo "installed: $hook"
  else
    echo "would $action: $hook"
  fi
done

for seed in "paths:$PATHS_FILE" "patterns:$PATTERNS_FILE" "whitelist:$WHITELIST_FILE"; do
  kind="${seed%%:*}"
  file="${seed#*:}"
  if exists "$file"; then
    echo "keep config: $(basename "$file")"
  elif $APPLY; then
    mkdir -p "$CONFIG_DIR"
    write_file_atomically "$file" 644 "seed_$kind"
    echo "seeded config: $(basename "$file") (comments only)"
  else
    echo "would seed config: $(basename "$file") (comments only)"
  fi
done

if $AIR_GAP; then
  if exists "$AIRGAP_FILE"; then
    echo "air-gap: already enabled"
  elif $APPLY; then
    mkdir -p "$CONFIG_DIR"
    : > "$AIRGAP_FILE"
    echo "air-gap: enabled; every push from this repository is blocked"
  else
    echo "would enable air-gap: create .vault-meta/perimeter-airgap"
  fi
elif exists "$AIRGAP_FILE"; then
  echo "air-gap: enabled (flag file already present)"
fi

if ! $APPLY; then
  echo "Dry run only. Repeat with --apply to install."
  exit 0
fi
echo "Done. With empty configuration only the built-in secrets baseline is active."
echo "This is a guard rail for manual commits and pushes, not a security boundary:"
echo "--no-verify, core.hooksPath and commits made without pre-commit (including"
echo "claude-obsidian checkpoint commits) are not checked."
