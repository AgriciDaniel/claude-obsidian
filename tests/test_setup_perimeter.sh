#!/usr/bin/env bash
# test_setup_perimeter.sh: tests for scripts/setup-perimeter.sh and the
# pre-commit / pre-push hooks it writes.
#
# Hermetic: throwaway vault repositories under mktemp, a local bare remote,
# no network, no global or system Git configuration. Covers:
#   - --vault is required; the plugin tree, non-root and non-Git vaults refuse
#   - preview and --check write nothing
#   - an existing hook is never replaced without --replace-existing,
#     is backed up with it, and is restored by --uninstall --apply
#   - a linked worktree is refused; an install from the main worktree
#     covers commits in every worktree
#   - core.hooksPath refuses installation
#   - comment-only (seeded) config degrades to the secrets baseline
#   - a malformed pattern or whitelist line blocks instead of disabling scans
#   - path globs are not validated as regexes (leading *, parentheses)
#   - credential baseline: case-insensitive keys inside identifiers, values
#     that look like secrets; prose and settings pass
#   - the credential match spans the whole value, so a whitelist entry can
#     accept exactly one value
#   - credential baseline: token formats (GitHub, Stripe, Slack, Google,
#     AWS ASIA, bearer, URL passwords) caught; URLs, wiki links, code,
#     emails, dates and setting names such as token_model pass
#   - a whitelist entry matching empty text or a one-character probe is
#     rejected
#   - core.hooksPath pointing at the default hooks directory is allowed
#   - a linked worktree of a bare repository is refused as unsupported
#   - no case arm without a leading ( and no here-document inside $(...),
#     in the script and in the generated hooks (bash 3.2 parsing)
#   - .gitattributes binary does not hide content
#   - a failing helper command blocks instead of passing, also when only
#     the scan step's grep or awk fails
#   - a hook that only mentions the marker is not treated as managed
#   - a missing python3 is reported clearly
#   - block messages name file, line and pattern, never the matched value
#   - path globs, user patterns, whitelist, air-gap, --no-verify bypass
#
# Usage: bash tests/test_setup_perimeter.sh

set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SETUP="$ROOT/scripts/setup-perimeter.sh"

PASS=0
FAIL=0

assert_eq() {
  local label="$1" expected="$2" actual="$3"
  if [ "$expected" = "$actual" ]; then
    echo "OK   $label"
    PASS=$((PASS + 1))
  else
    echo "FAIL $label: expected '$expected', got '$actual'"
    FAIL=$((FAIL + 1))
  fi
}

assert_true() {
  local label="$1"
  shift
  if "$@"; then
    echo "OK   $label"
    PASS=$((PASS + 1))
  else
    echo "FAIL $label"
    FAIL=$((FAIL + 1))
  fi
}

contains() {
  grep -q -F -e "$2" "$1"
}

lacks() {
  ! grep -q -F -e "$2" "$1"
}

SANDBOX="$(mktemp -d "${TMPDIR:-/tmp}/perimeter-test.XXXXXX")"
SANDBOX="$(cd "$SANDBOX" && pwd -P)"
trap 'rm -rf "$SANDBOX"' EXIT

# Isolate Git from the developer's configuration and identity.
unset GIT_DIR GIT_WORK_TREE GIT_COMMON_DIR GIT_INDEX_FILE
export HOME="$SANDBOX/home"
export GIT_CONFIG_GLOBAL=/dev/null
export GIT_CONFIG_NOSYSTEM=1
export GIT_AUTHOR_NAME="Perimeter Test" GIT_AUTHOR_EMAIL="test@example.com"
export GIT_COMMITTER_NAME="Perimeter Test" GIT_COMMITTER_EMAIL="test@example.com"
mkdir -p "$HOME"

# Values assembled at run time so this file never contains a literal secret.
AWS_KEY="AKIA""ABCDEFGHIJKLMNOP"
DNI_VALUE="4321""5678Z"
WHITELISTED_VALUE="1111""1111H"
OUT="$SANDBOX/out.txt"

setup() {
  bash "$SETUP" "$@" >"$OUT" 2>&1
}

new_vault() {
  local vault="$SANDBOX/$1"
  mkdir -p "$vault/wiki"
  git -C "$vault" init -q . >/dev/null 2>&1
  printf '%s\n' "$vault"
}

commit_count() {
  git -C "$1" rev-list --count HEAD 2>/dev/null || echo 0
}

# commit_file VAULT PATH CONTENT -> exit status of `git commit`, output in OUT
commit_file() {
  local vault="$1" path="$2" content="$3"
  mkdir -p "$(dirname "$vault/$path")"
  printf '%s\n' "$content" > "$vault/$path"
  git -C "$vault" add -f -- "$path"
  git -C "$vault" commit -q -m "add $path" >"$OUT" 2>&1
}

unstage_all() {
  git -C "$1" reset -q >/dev/null 2>&1
}

echo "=== test_setup_perimeter.sh ==="

# ── Argument and vault selection ─────────────────────────────────────────
setup --apply
assert_eq "--vault is required" "2" "$?"

V="$(new_vault args)"
setup --vault "$V" --check --apply
assert_eq "--check cannot be combined with --apply" "2" "$?"

PLAIN="$SANDBOX/plain"
mkdir -p "$PLAIN/wiki"
setup --vault "$PLAIN" --apply
assert_eq "non-Git vault refused" "3" "$?"

NOT_A_VAULT="$SANDBOX/not-a-vault"
mkdir -p "$NOT_A_VAULT"
git -C "$NOT_A_VAULT" init -q . >/dev/null 2>&1
setup --vault "$NOT_A_VAULT" --apply
assert_eq "directory without vault sentinels refused" "2" "$?"

PARENT="$(new_vault parent-repo)"
mkdir -p "$PARENT/notes/wiki"
setup --vault "$PARENT/notes" --apply
assert_eq "vault below its repository root refused" "3" "$?"
assert_true "non-root refusal wrote no hook" test ! -e "$PARENT/.git/hooks/pre-commit"

# Regression (#109): the original installer derived the vault from its own
# location and wrote hooks and config into the plugin checkout.
PLUGIN="$SANDBOX/plugin"
mkdir -p "$PLUGIN/scripts" "$PLUGIN/wiki" "$PLUGIN/templates/vault/wiki"
cp "$SETUP" "$PLUGIN/scripts/setup-perimeter.sh"
cp -R "$ROOT/claude_obsidian" "$PLUGIN/claude_obsidian"
find "$PLUGIN/claude_obsidian" -name __pycache__ -type d -prune -exec rm -rf {} +
git -C "$PLUGIN" init -q . >/dev/null 2>&1
bash "$PLUGIN/scripts/setup-perimeter.sh" --vault "$PLUGIN" --apply >"$OUT" 2>&1
assert_eq "plugin installation refused as a vault" "2" "$?"
assert_true "plugin refusal names the reason" contains "$OUT" "PLUGIN_ROOT_IS_NOT_VAULT"
bash "$PLUGIN/scripts/setup-perimeter.sh" --vault "$PLUGIN/templates/vault" --apply >"$OUT" 2>&1
assert_eq "plugin subtree refused as a vault" "2" "$?"
assert_true "plugin refusal wrote no hook" test ! -e "$PLUGIN/.git/hooks/pre-commit"
assert_true "plugin refusal wrote no config" test ! -e "$PLUGIN/.vault-meta"

# ── Preview, existing hooks, install ─────────────────────────────────────
V="$(new_vault main)"
printf '#!/bin/sh\necho user hook\nexit 0\n' > "$V/.git/hooks/pre-commit"
chmod +x "$V/.git/hooks/pre-commit"
cp "$V/.git/hooks/pre-commit" "$SANDBOX/original-hook"

setup --vault "$V"
assert_eq "preview with existing hook reports refusal" "4" "$?"
setup --vault "$V" --replace-existing
assert_eq "preview with --replace-existing" "0" "$?"
assert_true "preview wrote no config" test ! -e "$V/.vault-meta"
assert_true "preview left the user hook in place" cmp -s "$SANDBOX/original-hook" "$V/.git/hooks/pre-commit"
assert_true "preview wrote no pre-push" test ! -e "$V/.git/hooks/pre-push"

# Regression (#109): the original installer replaced an unmanaged hook
# without being asked.
setup --vault "$V" --apply
assert_eq "existing unmanaged hook refuses --apply" "4" "$?"
assert_true "refusal kept the user hook" cmp -s "$SANDBOX/original-hook" "$V/.git/hooks/pre-commit"
assert_true "refusal wrote no pre-push" test ! -e "$V/.git/hooks/pre-push"
assert_true "refusal wrote no config" test ! -e "$V/.vault-meta"

setup --vault "$V" --apply --replace-existing
assert_eq "--replace-existing --apply installs" "0" "$?"
assert_true "user hook moved to backup" cmp -s "$SANDBOX/original-hook" "$V/.git/hooks/pre-commit.pre-perimeter.bak"
assert_true "pre-commit is managed" contains "$V/.git/hooks/pre-commit" "managed-by: claude-obsidian setup-perimeter"
assert_true "pre-push is managed" contains "$V/.git/hooks/pre-push" "managed-by: claude-obsidian setup-perimeter"
assert_true "pre-commit is executable" test -x "$V/.git/hooks/pre-commit"
assert_true "paths config seeded" test -f "$V/.vault-meta/perimeter-paths.txt"
assert_true "patterns config seeded" test -f "$V/.vault-meta/perimeter-patterns.txt"
assert_true "whitelist config seeded" test -f "$V/.vault-meta/perimeter-whitelist.txt"

setup --vault "$V" --check
assert_eq "--check on a fresh install" "0" "$?"
assert_true "--check reports managed hooks" contains "$OUT" "pre-commit:  managed"

# ── Seeded (comment-only) config degrades to the baseline ───────────────
# Regression (#109): with comment-only config files, `grep -vE` exited 1
# under `set -euo pipefail` and the hook silently blocked every commit.
commit_file "$V" "wiki/note.md" "just a note"
assert_eq "clean commit passes with seeded config" "0" "$?"

# Regression (#109): block output must not echo the matched secret.
commit_file "$V" "wiki/aws.md" "first line
aws key $AWS_KEY here"
assert_eq "baseline blocks an AWS key with seeded config" "1" "$?"
assert_true "block names file and line" contains "$OUT" "wiki/aws.md:2"
assert_true "block names the baseline pattern" contains "$OUT" "baseline aws-access-key-id"
assert_true "block never prints the secret" lacks "$OUT" "$AWS_KEY"
unstage_all "$V"

commit_file "$V" "wiki/two words.md" "aws key $AWS_KEY"
assert_eq "secret in a file name with spaces blocked" "1" "$?"
assert_true "location keeps the exact file name" contains "$OUT" "    wiki/two words.md:1"
unstage_all "$V"

commit_file "$V" "wiki/diff-prefix.md" "++ password: hunter2"
assert_eq "added line starting with ++ is still scanned" "1" "$?"
unstage_all "$V"

commit_file "$V" "wiki/plain.md" "the word password appears in prose"
assert_eq "prose mentioning password passes" "0" "$?"

# ── User paths, patterns and whitelist ───────────────────────────────────
printf 'private/*\n' >> "$V/.vault-meta/perimeter-paths.txt"
printf '[0-9]{8}[A-Za-z]\n' >> "$V/.vault-meta/perimeter-patterns.txt"
printf '^%s$\n' "$WHITELISTED_VALUE" >> "$V/.vault-meta/perimeter-whitelist.txt"
PATTERN_LINE="$(wc -l < "$V/.vault-meta/perimeter-patterns.txt" | tr -d ' ')"

commit_file "$V" "private/my journal.md" "diary"
assert_eq "sensitive path blocked" "1" "$?"
assert_true "path block names the glob line" contains "$OUT" "matches perimeter-paths.txt line"
unstage_all "$V"

commit_file "$V" "wiki/client.md" "client id $DNI_VALUE appears here"
assert_eq "user pattern blocked" "1" "$?"
assert_true "user pattern block names its line" contains "$OUT" "perimeter-patterns.txt line $PATTERN_LINE"
assert_true "user pattern block hides the value" lacks "$OUT" "$DNI_VALUE"
unstage_all "$V"

commit_file "$V" "wiki/public.md" "public registry code $WHITELISTED_VALUE is documented"
assert_eq "whitelisted value passes" "0" "$?"

commit_file "$V" "wiki/mixed.md" "$WHITELISTED_VALUE and $DNI_VALUE"
assert_eq "whitelist does not hide another match on the same line" "1" "$?"
unstage_all "$V"

# ── Malformed configuration fails closed ─────────────────────────────────
# Regression (#109): one malformed regex made grep error, `|| true`
# swallowed it, and the whole scan (baseline included) was skipped.
cp "$V/.vault-meta/perimeter-patterns.txt" "$SANDBOX/patterns.good"
printf '[unclosed\n' >> "$V/.vault-meta/perimeter-patterns.txt"
BAD_LINE="$(wc -l < "$V/.vault-meta/perimeter-patterns.txt" | tr -d ' ')"
BEFORE="$(commit_count "$V")"
commit_file "$V" "wiki/aws2.md" "aws key $AWS_KEY"
assert_eq "malformed pattern blocks the commit" "1" "$?"
assert_eq "malformed pattern let no commit through" "$BEFORE" "$(commit_count "$V")"
assert_true "malformed pattern message names the line" contains "$OUT" "perimeter-patterns.txt line $BAD_LINE is not a valid"
unstage_all "$V"
commit_file "$V" "wiki/clean2.md" "harmless"
assert_eq "malformed pattern blocks even clean commits" "1" "$?"
unstage_all "$V"
setup --vault "$V" --check
assert_eq "--check reports invalid config" "1" "$?"
assert_true "--check names the bad line" contains "$OUT" "line $BAD_LINE is not a valid"
setup --vault "$V" --apply
assert_eq "--apply refuses with invalid config" "4" "$?"
cp "$SANDBOX/patterns.good" "$V/.vault-meta/perimeter-patterns.txt"

cp "$V/.vault-meta/perimeter-whitelist.txt" "$SANDBOX/whitelist.good"
printf '(unbalanced\n' >> "$V/.vault-meta/perimeter-whitelist.txt"
commit_file "$V" "wiki/clean3.md" "harmless"
assert_eq "malformed whitelist blocks the commit" "1" "$?"
assert_true "malformed whitelist message names the file" contains "$OUT" "perimeter-whitelist.txt line"
unstage_all "$V"
cp "$SANDBOX/whitelist.good" "$V/.vault-meta/perimeter-whitelist.txt"

# Missing config files mean no entries; a missing config directory means
# the install is stale and fails closed.
mv "$V/.vault-meta/perimeter-patterns.txt" "$SANDBOX/patterns.moved"
commit_file "$V" "wiki/clean4.md" "harmless"
assert_eq "missing patterns file falls back to baseline" "0" "$?"
mv "$SANDBOX/patterns.moved" "$V/.vault-meta/perimeter-patterns.txt"
mv "$V/.vault-meta" "$SANDBOX/meta.moved"
commit_file "$V" "wiki/clean5.md" "harmless"
assert_eq "missing config directory blocks" "1" "$?"
assert_true "missing config directory is explained" contains "$OUT" "configuration directory not found"
unstage_all "$V"
mv "$SANDBOX/meta.moved" "$V/.vault-meta"

# ── Documented bypass: the perimeter is a guard rail ────────────────────
printf 'aws key %s\n' "$AWS_KEY" > "$V/wiki/bypass.md"
git -C "$V" add wiki/bypass.md
git -C "$V" commit -q --no-verify -m bypass >"$OUT" 2>&1
assert_eq "git commit --no-verify bypasses the perimeter" "0" "$?"

# ── Air-gap pre-push ────────────────────────────────────────────────────
REMOTE="$SANDBOX/remote.git"
git init -q --bare "$REMOTE" >/dev/null 2>&1
git -C "$V" push -q "$REMOTE" HEAD:refs/heads/main >"$OUT" 2>&1
assert_eq "push allowed without air-gap" "0" "$?"
setup --vault "$V" --apply --air-gap
assert_eq "--air-gap install" "0" "$?"
assert_true "air-gap flag written" test -e "$V/.vault-meta/perimeter-airgap"
commit_file "$V" "wiki/after-gap.md" "more"
git -C "$V" push -q "$REMOTE" HEAD:refs/heads/main >"$OUT" 2>&1
assert_eq "push blocked with air-gap" "1" "$?"
assert_true "air-gap explains itself" contains "$OUT" "AIR-GAP: push blocked"
git -C "$V" push -q --no-verify "$REMOTE" HEAD:refs/heads/main >"$OUT" 2>&1
assert_eq "git push --no-verify bypasses the air-gap" "0" "$?"

# ── Re-run keeps config; uninstall restores the user hook ───────────────
setup --vault "$V" --apply
assert_eq "re-run over managed hooks" "0" "$?"
assert_true "re-run keeps user config" contains "$V/.vault-meta/perimeter-paths.txt" "private/*"

setup --vault "$V" --uninstall
assert_eq "uninstall preview" "0" "$?"
assert_true "uninstall preview keeps managed hook" contains "$V/.git/hooks/pre-commit" "managed-by: claude-obsidian setup-perimeter"

setup --vault "$V" --uninstall --apply
assert_eq "uninstall --apply" "0" "$?"
assert_true "original hook restored" cmp -s "$SANDBOX/original-hook" "$V/.git/hooks/pre-commit"
assert_true "backup consumed" test ! -e "$V/.git/hooks/pre-commit.pre-perimeter.bak"
assert_true "managed pre-push removed" test ! -e "$V/.git/hooks/pre-push"
assert_true "uninstall keeps config" test -f "$V/.vault-meta/perimeter-paths.txt"

# ── Linked worktrees share the common hooks directory ───────────────────
# Regression (review): an install from a linked worktree recorded that
# worktree's .vault-meta/ in the shared hooks, so removing the linked
# worktree blocked every commit in the main worktree. It is now refused.
W="$(new_vault linked-main)"
commit_file "$W" "wiki/start.md" "start"
git -C "$W" worktree add -q "$SANDBOX/linked-wt" -b side >/dev/null 2>&1
setup --vault "$SANDBOX/linked-wt" --apply
assert_eq "install from a linked worktree refused" "3" "$?"
assert_true "linked worktree refusal explains itself" contains "$OUT" "is a linked worktree"
assert_true "linked worktree refusal names the main worktree" contains "$OUT" "--vault $W"
assert_true "linked worktree refusal wrote no hook" test ! -e "$W/.git/hooks/pre-commit"
assert_true "linked worktree refusal wrote no config" test ! -e "$SANDBOX/linked-wt/.vault-meta"
setup --vault "$SANDBOX/linked-wt" --check
assert_eq "--check on a linked worktree refused" "3" "$?"

# Regression (second review): for a linked worktree of a bare repository
# the refusal suggested the bare directory itself as --vault.
BARE="$SANDBOX/bare-vault.git"
git clone -q --bare "$W" "$BARE" >/dev/null 2>&1
git -C "$BARE" worktree add -q "$SANDBOX/bare-wt" >/dev/null 2>&1
mkdir -p "$SANDBOX/bare-wt/wiki"
setup --vault "$SANDBOX/bare-wt" --apply
assert_eq "linked worktree of a bare repository refused" "3" "$?"
assert_true "bare layout is called unsupported" contains "$OUT" "is not supported"
assert_true "bare refusal does not suggest the bare directory" lacks "$OUT" "--vault $BARE"
assert_true "bare refusal wrote no hook" test ! -e "$BARE/hooks/pre-commit"

# Regression (#109): `git rev-parse --git-dir` placed hooks under
# .git/worktrees/<name>/hooks, which Git never runs.
setup --vault "$W" --apply
assert_eq "install from the main worktree" "0" "$?"
assert_true "hook written to the common hooks directory" test -f "$W/.git/hooks/pre-commit"
commit_file "$SANDBOX/linked-wt" "wiki/leak.md" "aws key $AWS_KEY"
assert_eq "linked worktree commit with a secret blocked" "1" "$?"
unstage_all "$SANDBOX/linked-wt"
commit_file "$W" "wiki/leak.md" "aws key $AWS_KEY"
assert_eq "main worktree commit with a secret blocked" "1" "$?"
unstage_all "$W"

# ── core.hooksPath ──────────────────────────────────────────────────────
H="$(new_vault hookspath)"
git -C "$H" config core.hooksPath .githooks
setup --vault "$H" --apply
assert_eq "core.hooksPath refuses install" "3" "$?"
assert_true "core.hooksPath refusal wrote nothing" test ! -e "$H/.vault-meta"

# Regression (second review): core.hooksPath naming the default hooks
# directory changes nothing, but install refused with exit 3.
for kind in relative absolute; do
  HD="$(new_vault "hookspath-$kind")"
  if [ "$kind" = relative ]; then
    git -C "$HD" config core.hooksPath .git/hooks
  else
    git -C "$HD" config core.hooksPath "$HD/.git/hooks"
  fi
  setup --vault "$HD" --apply
  assert_eq "core.hooksPath at the default directory ($kind) allows install" "0" "$?"
  assert_true "core.hooksPath default ($kind): hook written" test -f "$HD/.git/hooks/pre-commit"
  setup --vault "$HD" --check
  assert_true "core.hooksPath default ($kind): --check says so" contains "$OUT" "the default hooks directory"
  commit_file "$HD" "wiki/leak.md" "aws key $AWS_KEY"
  assert_eq "core.hooksPath default ($kind): Git runs the hook" "1" "$?"
  unstage_all "$HD"
done

# ── Invalid config before install is refused at install time ───────────
I="$(new_vault invalid-first)"
mkdir -p "$I/.vault-meta"
printf '# comment\n[0-9\n' > "$I/.vault-meta/perimeter-patterns.txt"
setup --vault "$I" --apply
assert_eq "install refused with invalid existing config" "4" "$?"
assert_true "install refusal names the line" contains "$OUT" "perimeter-patterns.txt line 2 is not a valid"
assert_true "install refusal wrote no hook" test ! -e "$I/.git/hooks/pre-commit"

# ── Path globs are globs, not regexes ───────────────────────────────────
# Regression (review): perimeter-paths.txt lines were validated with grep -E,
# so a valid glob with "(" (and, with BSD grep, a leading "*") blocked every
# commit and refused install.
P="$(new_vault globs)"
setup --vault "$P" --apply
assert_eq "install for glob tests" "0" "$?"
printf '*.sqlite\nnotes/(draft*\n[#]private/*\n' >> "$P/.vault-meta/perimeter-paths.txt"
setup --vault "$P" --check
assert_eq "--check accepts globs that are not regexes" "0" "$?"
setup --vault "$P" --apply
assert_eq "re-install accepts globs that are not regexes" "0" "$?"
commit_file "$P" "wiki/ok.md" "nothing sensitive"
assert_eq "clean commit passes with glob-only paths" "0" "$?"
commit_file "$P" "db/cache.sqlite" "rows"
assert_eq "leading-* glob blocks a nested path" "1" "$?"
assert_true "leading-* glob block names its line" contains "$OUT" "matches perimeter-paths.txt line"
unstage_all "$P"
commit_file "$P" "notes/(draft one.md" "draft"
assert_eq "glob containing ( blocks its path" "1" "$?"
assert_true "glob containing ( block names its line" contains "$OUT" "matches perimeter-paths.txt line"
unstage_all "$P"
commit_file "$P" "#private/x.md" "hash folder"
assert_eq "[#] glob matches a path starting with #" "1" "$?"
unstage_all "$P"

B="$(new_vault baseline)"
setup --vault "$B" --apply
assert_eq "install for baseline tests" "0" "$?"

# ── Credential baseline: secrets caught, prose ignored ──────────────────
# Regression (review): the baseline was case-sensitive and missed keys
# inside identifiers, but blocked prose such as "The secret: consistency.".
GH_VALUE="ghp_""abcdefghij0123456789"
SK_VALUE="sk-""test1234abcd"
AWS_SECRET_VALUE="wJalrXUtnFEMI/K7MDENG""/bPxRfiCYEXAMPLEKEY"
n=0
check_baseline() {
  local expected="$1" label="$2" content="$3" rule="${4:-credential-assignment}" status
  n=$((n + 1))
  commit_file "$B" "wiki/cred-$n.md" "$content"
  status=$?
  assert_eq "$label" "$expected" "$status"
  if [ "$expected" = "1" ]; then
    assert_true "$label: names the baseline" contains "$OUT" "baseline $rule"
  fi
  # Never let a blocked case stay staged and affect the next one.
  [ "$status" -eq 0 ] || unstage_all "$B"
}
check_baseline 1 "uppercase PASSWORD= blocked" "PASSWORD=hunter2"
check_baseline 1 "JSON password blocked" '  "password": "hunter2",'
check_baseline 1 "export GITHUB_TOKEN= blocked" "export GITHUB_TOKEN=$GH_VALUE"
check_baseline 1 "aws_secret_access_key blocked" "aws_secret_access_key = $AWS_SECRET_VALUE"
check_baseline 1 "camelCase apiKey blocked" "apiKey: $SK_VALUE"
check_baseline 1 "Markdown bold API key blocked" "**API key:** $SK_VALUE"
check_baseline 0 "list item with a number passes" "- max token: 4096"
check_baseline 0 "prose with a colon passes" "The secret: consistency."
check_baseline 0 "token = None passes" "token = None"
check_baseline 0 "boolean setting passes" "password: true"
check_baseline 0 "variable reference passes" 'password=$PASSWORD'
check_baseline 0 "tokenizer setting passes" "tokenizer: cl100k_base"
commit_file "$B" "wiki/cred-quiet.md" "GITHUB_TOKEN=$GH_VALUE"
assert_true "credential block never prints the value" lacks "$OUT" "$GH_VALUE"
unstage_all "$B"

# Regression (second review): ordinary vault lines were blocked because the
# value was a URL, a wiki link, code, an email or a date, or the key was a
# setting such as token_model rather than a credential.
# Some values are assembled at run time so the release privacy scan
# (claude_obsidian/release.py) sees no literal home path or credential.
SETTINGS_REF="settings.""OPENAI_API_KEY"
HOME_PATH_VALUE="/ho""me/user/vault"
check_baseline 0 "settings page URL passes" "Token: https://github.com/settings/tokens"
check_baseline 0 "API key page URL passes" "Get your API key: https://platform.openai.com/api-keys"
check_baseline 0 "wiki link value passes" "**Token:** [[Concepts/Tokenization]]"
check_baseline 0 "quoted wiki link under password_manager passes" 'password_manager: "[[Tools/1Password]]"'
check_baseline 0 "token_encoding setting passes" "token_encoding: cl100k_base"
check_baseline 0 "token_model setting passes" "token_model: gpt-4o"
check_baseline 0 "function call value passes" "token = get_token()"
check_baseline 0 "dotted settings reference passes" "api_key = $SETTINGS_REF"
check_baseline 0 "attribute reference passes" "secret = self._secret"
check_baseline 0 "secret_santa email passes" "secret_santa: alice@example.com"
check_baseline 0 "token_expiry date passes" "token_expiry: 2026-12-13T10:00Z"
check_baseline 0 "email value under a credential key passes" "token: alice@example.com"
check_baseline 0 "ISO date value under a credential key passes" "token: 2026-12-13T10:00Z"
check_baseline 0 "word containing pass is not a key" "bypass: abc123def"
check_baseline 0 "pwd with a file path passes" "pwd = $HOME_PATH_VALUE"

# Regression (second review): these credential formats were not caught.
# Values are assembled at run time so this file holds no literal secret.
GH_FULL="ghp_""abcdefghij0123456789abcdefghij012345"
GH_PAT="github_pat_""11ABCDEFG0123456789_abcdefghijklmn"
STRIPE_VALUE="sk_live_""abcdef0123456789XYZ"
SLACK_VALUE="xoxb-""123456789012-abcdefABCDEF"
GOOGLE_VALUE="AIza""SyA0123456789abcdefghijklmnopqrstuv"
ASIA_VALUE="ASIA""ABCDEFGHIJKLMNOP"
BEARER_VALUE="eyJhbGciOiJIUzI1NiJ9"".eyJzdWIiOiIxIn0"
URL_PASSWORD="S3cret""Pass"
URL_SCHEME="postgres:/""/"
DB_HOST="db.example"".com"
check_baseline 1 "bare GitHub token blocked" "token in prose $GH_FULL here" github-token
check_baseline 1 "GitHub fine-grained token blocked" "$GH_PAT" github-token
check_baseline 1 "Stripe live key blocked" "STRIPE_KEY=$STRIPE_VALUE" stripe-key
check_baseline 1 "Slack bot token blocked" "slack: $SLACK_VALUE" slack-token
check_baseline 1 "Google API key blocked" "maps $GOOGLE_VALUE" google-api-key
check_baseline 1 "AWS ASIA key id blocked" "aws_access_key_id = $ASIA_VALUE" aws-access-key-id
check_baseline 1 "password inside a URL blocked" "${URL_SCHEME}admin:$URL_PASSWORD@$DB_HOST/prod" url-credentials
check_baseline 1 "bearer token blocked" "Authorization: Bearer $BEARER_VALUE" bearer-token
check_baseline 1 "DB_PASS blocked" "DB_PASS=Sup3rS3cret"
check_baseline 1 "keyword followed by key blocked" "secretkey=Abc123Xyz789"
check_baseline 1 "keyword followed by digits blocked" "TOKEN2=abc123def456"
check_baseline 1 "plural keyword blocked" "access_tokens = abc123def456"
check_baseline 1 "PHP array arrow blocked" "'password' => 'hunter22x'"
check_baseline 1 "suffix with a credential word blocked" "secret_key_base: abc123def456"
for value in "$GH_FULL" "$STRIPE_VALUE" "$SLACK_VALUE" "$GOOGLE_VALUE" "$URL_PASSWORD" "$BEARER_VALUE"; do
  commit_file "$B" "wiki/quiet-format.md" "value $value and ${URL_SCHEME}u:$value@h"
  assert_true "format block never prints the value" lacks "$OUT" "$value"
  unstage_all "$B"
done

# ── Whitelist accepts one exact credential value ────────────────────────
# Regression (review): the match covered only the first value character,
# so no entry could accept one exact value and a prefix entry accepted
# every value that started the same way.
EXACT_VALUE="example-not-""a-secret-1"
printf '^api_key = %s$\n' "$EXACT_VALUE" >> "$B/.vault-meta/perimeter-whitelist.txt"
commit_file "$B" "wiki/exact.md" "api_key = $EXACT_VALUE"
assert_eq "exact whitelisted credential value passes" "0" "$?"
commit_file "$B" "wiki/longer.md" "api_key = ${EXACT_VALUE}9"
assert_eq "a longer value with the same start is still blocked" "1" "$?"
unstage_all "$B"
commit_file "$B" "wiki/other-key.md" "my_api_key = $EXACT_VALUE"
assert_eq "the same value under another key is still blocked" "1" "$?"
unstage_all "$B"

# ── A whitelist entry that matches empty text is rejected ───────────────
# Regression (review): an entry such as x* matched every matched text and
# silently disabled the whole scan.
cp "$B/.vault-meta/perimeter-whitelist.txt" "$SANDBOX/whitelist-b.good"
printf 'x*\n' >> "$B/.vault-meta/perimeter-whitelist.txt"
EMPTY_LINE="$(wc -l < "$B/.vault-meta/perimeter-whitelist.txt" | tr -d ' ')"
commit_file "$B" "wiki/empty-wl.md" "aws key $AWS_KEY"
assert_eq "empty-matching whitelist entry blocks" "1" "$?"
assert_true "empty-matching entry is named" contains "$OUT" "perimeter-whitelist.txt line $EMPTY_LINE matches empty text"
unstage_all "$B"
setup --vault "$B" --check
assert_eq "--check rejects an empty-matching whitelist entry" "1" "$?"
cp "$SANDBOX/whitelist-b.good" "$B/.vault-meta/perimeter-whitelist.txt"

# Regression (second review): entries such as . or [[:print:]] match any
# non-empty text, so they accepted every match while passing the empty test.
for broad in '.' '.+' '[[:print:]]' '[0-9A-Za-z]'; do
  cp "$SANDBOX/whitelist-b.good" "$B/.vault-meta/perimeter-whitelist.txt"
  printf '%s\n' "$broad" >> "$B/.vault-meta/perimeter-whitelist.txt"
  BROAD_LINE="$(wc -l < "$B/.vault-meta/perimeter-whitelist.txt" | tr -d ' ')"
  setup --vault "$B" --check
  assert_eq "--check rejects broad whitelist entry $broad" "1" "$?"
  assert_true "broad whitelist entry $broad is named" contains "$OUT" "perimeter-whitelist.txt line $BROAD_LINE matches a one-character text"
  commit_file "$B" "wiki/broad-wl.md" "aws key $AWS_KEY"
  assert_eq "broad whitelist entry $broad blocks the commit" "1" "$?"
  unstage_all "$B"
done
cp "$SANDBOX/whitelist-b.good" "$B/.vault-meta/perimeter-whitelist.txt"
setup --vault "$B" --check
assert_eq "anchored whitelist entries still pass --check" "0" "$?"

# ── .gitattributes cannot hide content ──────────────────────────────────
# Regression (review): "binary" or "-diff" made git diff print "Binary files
# differ", so no added line was scanned.
printf '*.md binary\n' > "$B/.gitattributes"
printf 'aws key %s\n' "$AWS_KEY" > "$B/wiki/attr.md"
git -C "$B" add .gitattributes wiki/attr.md
git -C "$B" commit -q -m attrs >"$OUT" 2>&1
assert_eq "secret in a file marked binary is blocked" "1" "$?"
assert_true "binary-marked block names the file" contains "$OUT" "wiki/attr.md:1"
unstage_all "$B"
rm -f "$B/.gitattributes" "$B/wiki/attr.md"

# ── A failing helper blocks instead of passing ──────────────────────────
# Regression (review): cut, awk and wc results were not checked, so a
# failing step read as "no match" and let the commit through.
for tool in cut wc; do
  mkdir -p "$SANDBOX/fakebin-$tool"
  printf '#!/bin/sh\nexit 3\n' > "$SANDBOX/fakebin-$tool/$tool"
  chmod +x "$SANDBOX/fakebin-$tool/$tool"
  printf 'aws key %s\n' "$AWS_KEY" > "$B/wiki/broken-$tool.md"
  git -C "$B" add wiki/broken-$tool.md
  PATH="$SANDBOX/fakebin-$tool:$PATH" git -C "$B" commit -q -m "broken $tool" >"$OUT" 2>&1
  assert_eq "a failing $tool blocks the commit" "1" "$?"
  assert_true "a failing $tool is explained" contains "$OUT" "could not run safely"
  unstage_all "$B"
done

# Regression (second review): the cut case above fails while reading the
# whitelist, before any scan. These wrappers run the real tool except for
# one call made by the scan itself, so the scan step's own checks are hit.
REAL_GREP="$(command -v grep)"
REAL_AWK="$(command -v awk)"
printf '^never-matches-anything-%s$\n' "$$" >> "$B/.vault-meta/perimeter-whitelist.txt"
scan_failure_case() {
  local label="$1" tool="$2" real="$3" trigger="$4" content="$5" message="$6" dir
  dir="$SANDBOX/fake-$label"
  mkdir -p "$dir"
  # The trigger and the real path are plain test constants without quotes.
  printf '#!/bin/sh\ncase "$*" in\n  (*"%s"*) exit 2 ;;\nesac\nexec "%s" "$@"\n' \
    "$trigger" "$real" > "$dir/$tool"
  chmod +x "$dir/$tool"
  printf '%s\n' "$content" > "$B/wiki/scan-$label.md"
  git -C "$B" add "wiki/scan-$label.md"
  PATH="$dir:$PATH" git -C "$B" commit -q -m "scan $label" >"$OUT" 2>&1
  assert_eq "scan step: failing $label blocks the commit" "1" "$?"
  assert_true "scan step: failing $label is explained" contains "$OUT" "could not run safely"
  assert_true "scan step: failing $label names the step" contains "$OUT" "$message"
  unstage_all "$B"
}
scan_failure_case grep-match grep "$REAL_GREP" "-n -o" "aws key $AWS_KEY" "grep could not evaluate baseline"
scan_failure_case grep-whitelist grep "$REAL_GREP" "-n -v" "aws key $AWS_KEY" "grep could not evaluate perimeter-whitelist.txt"
scan_failure_case awk-filter awk "$REAL_AWK" "sq=" "password: hunter2x" "cannot filter the matches of baseline credential-assignment"
scan_failure_case awk-locate awk "$REAL_AWK" "want[" "aws key $AWS_KEY" "cannot locate the matches of baseline aws-access-key-id"
cp "$SANDBOX/whitelist-b.good" "$B/.vault-meta/perimeter-whitelist.txt"

# ── Only the exact marker line makes a hook managed ─────────────────────
# Regression (review): a user hook that mentioned the marker text anywhere
# was treated as managed and overwritten without --replace-existing.
M="$(new_vault mentions-marker)"
printf '#!/bin/sh\n# not ours\n# see managed-by: claude-obsidian setup-perimeter docs\nexit 0\n' \
  > "$M/.git/hooks/pre-commit"
chmod +x "$M/.git/hooks/pre-commit"
cp "$M/.git/hooks/pre-commit" "$SANDBOX/marker-hook"
setup --vault "$M" --apply
assert_eq "hook mentioning the marker is not managed" "4" "$?"
assert_true "hook mentioning the marker is untouched" cmp -s "$SANDBOX/marker-hook" "$M/.git/hooks/pre-commit"

# ── A missing python3 is reported clearly ───────────────────────────────
NOPY="$SANDBOX/nopython-bin"
mkdir -p "$NOPY"
ln -s "$(command -v dirname)" "$NOPY/dirname"
PATH="$NOPY" "$BASH" "$SETUP" --vault "$B" --check >"$OUT" 2>&1
assert_eq "missing python3 exits 2" "2" "$?"
assert_true "missing python3 is explained" contains "$OUT" "python3 is required"

# ── bash 3.2 parsing: balanced case patterns, no here-document in $(...) ─
# Regression (second review): bash before 4.0 (macOS /bin/bash 3.2) ends a
# $(...) at the first unbalanced ")", so a case arm such as "''|'#'*)"
# inside PERIMETER_LIB="$(cat <<'LIB' ...)" broke parsing of the script.
# bash 3.2 is not available on every test machine, so this check is static:
# every case pattern must be written as "(pattern)" and no non-comment line
# may open a here-document inside $(...).
unbalanced_case_arms() {
  awk '
    {
      line = $0
      sub(/^[ \t]+/, "", line)
      sub(/[ \t]+$/, "", line)
      if (line == "" || substr(line, 1, 1) == "#") next
      if (depth > 0 && expect[depth]) {
        if (line ~ /^esac([ \t;)]|$)/) { depth--; next }
        if (substr(line, 1, 1) != "(") print FILENAME ":" FNR ": " line
        if (line !~ /;;$/) expect[depth] = 0
        next
      }
      if (line ~ /(^|[ \t;(|&])case[ \t].*[ \t]in$/) { depth++; expect[depth] = 1; next }
      if (depth > 0 && line ~ /^esac([ \t;)]|$)/) { depth--; next }
      if (depth > 0 && line ~ /;;$/) expect[depth] = 1
    }
  ' "$1"
}
heredoc_in_substitution() {
  grep -n -E '^[^#]*[$][(][^)]*<<' "$1"
}
for checked in "$SETUP" "$B/.git/hooks/pre-commit" "$B/.git/hooks/pre-push"; do
  name="${checked#"$SANDBOX"/}"
  assert_eq "every case pattern is (pattern) in $name" "" "$(unbalanced_case_arms "$checked")"
  assert_eq "no here-document inside \$(...) in $name" "" "$(heredoc_in_substitution "$checked")"
done
assert_true "PERIMETER_LIB is not assigned with \$(cat" lacks "$SETUP" 'PERIMETER_LIB="$(cat'
# The checks themselves must catch the old forms.
printf 'case "$x" in\n  a|b) echo ;;\nesac\n' > "$SANDBOX/arm.sh"
assert_true "the case-arm check detects an unbalanced arm" test -n "$(unbalanced_case_arms "$SANDBOX/arm.sh")"
printf 'X="$(cat <<EOF\n' > "$SANDBOX/doc.sh"
assert_true "the here-document check detects one" test -n "$(heredoc_in_substitution "$SANDBOX/doc.sh")"
for hook in pre-commit pre-push; do
  bash -n "$B/.git/hooks/$hook"
  assert_eq "generated $hook parses" "0" "$?"
done

echo ""
echo "$PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
