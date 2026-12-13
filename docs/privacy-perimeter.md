# Privacy perimeter

The privacy perimeter is an opt-in pair of local Git hooks for a vault that
lives in its own Git repository. It stops an ordinary `git commit` that would
add a secret or content you listed as sensitive, and it can block every
`git push` from a vault that must never leave the machine.

It is a guard rail for manual commits and pushes, not a security boundary.
Read [What it does not cover](#what-it-does-not-cover) before relying on it.

The design comes from a community proposal by @HeroiDeComic
([#108](https://github.com/AgriciDaniel/claude-obsidian/issues/108),
[#109](https://github.com/AgriciDaniel/claude-obsidian/pull/109)).

## Install

The vault must be the root of its own Git repository, in the main worktree.
Pass it explicitly; the script refuses the plugin installation and any folder
inside it, and it refuses a linked worktree (`git worktree add`) with a
message that names the main worktree to use instead. A linked worktree of a
bare repository is not supported, because there is no main worktree to hold
`.vault-meta/`; use a normal (non-bare) clone as the vault.

```bash
bash scripts/setup-perimeter.sh --vault <vault>
bash scripts/setup-perimeter.sh --vault <vault> --apply
```

The first command is a read-only preview. `--apply` writes:

- `pre-commit` and `pre-push` into the hooks directory that
  `git rev-parse --git-path hooks` reports. Every worktree of the repository
  shares it, so one install covers them all. The hooks read their
  configuration from `.vault-meta/` in the main worktree, also for commits
  made in a linked worktree. A linked worktree is refused because recording
  its `.vault-meta/` would break every commit once that worktree is removed.
- `.vault-meta/perimeter-paths.txt`, `perimeter-patterns.txt` and
  `perimeter-whitelist.txt`, seeded with comments only. Existing files are
  never overwritten. The vault template's `.gitignore` ignores
  `.vault-meta/`; check that yours does, because these files describe what you
  consider sensitive.

Options:

| Option | Effect |
|---|---|
| `--air-gap` | Creates `.vault-meta/perimeter-airgap`; `pre-push` then blocks every push |
| `--replace-existing` | Allows replacing a hook this script did not write (see below) |
| `--check` | Read-only status: hooks, `core.hooksPath`, air-gap, entry counts, config validation |
| `--uninstall` | Preview removal; add `--apply` to remove the managed hooks |

If a `pre-commit` or `pre-push` hook already exists and was not written by
this script, installation stops and nothing is written. With
`--replace-existing`, the existing hook is moved to
`<hook>.pre-perimeter.bak`. It does not run while the perimeter is installed,
and `--uninstall --apply` puts it back. Configuration files are kept on
uninstall.

If `core.hooksPath` is set (by you or by a hook manager) to another
directory, Git does not run hooks from the default directory, so
installation is refused. Add the checks to the tool that owns
`core.hooksPath` instead. A `core.hooksPath` that resolves to the default
hooks directory itself (for example `.git/hooks`) changes nothing and is
accepted.

Exit codes: `0` success, `1` `--check` found invalid configuration, `2` usage
or vault selection error (including `python3` missing, which vault selection
needs), `3` Git repository problem (including a linked worktree or a bare
repository layout), `4` refused to change files.

## What pre-commit checks

1. **Staged paths.** Each line of `perimeter-paths.txt` is a shell glob (not
   a regular expression) matched against the repository-relative path of
   every added or modified file. `*` matches any characters, `/` included,
   so `private/*` covers the whole folder and `*.sqlite` matches
   `db/cache.sqlite`. `?` matches one character and `[...]` one character
   from a set; other characters, `(` included, match themselves (a
   backslash escapes the character after it).
2. **Added lines.** Every line the commit adds is checked against:
   - a built-in baseline that is always active (see
     [The secrets baseline](#the-secrets-baseline));
   - each line of `perimeter-patterns.txt`, an extended regular expression in
     `grep -E` syntax.
3. **Whitelist.** A match is ignored when the matched text (not the whole
   line) matches a line of `perimeter-whitelist.txt`. Anchor an entry with
   `^` and `$` to accept one exact value, for example `^12345678Z$`. For the
   baseline credential check the matched text runs from the key name to the
   end of the value, so the line `api_key = example-not-a-secret-1` is
   accepted by `^api_key = example-not-a-secret-1$` and any other value
   under that key is still blocked. An entry that matches empty text (such
   as `x*`) or a one-character text such as `x`, `0` or `A` (such as `.`,
   `.+` or `[[:print:]]`) would accept every or almost every match, so it is
   rejected like an invalid one.

In all three files, blank lines and lines whose first non-blank character is
`#` are ignored, as are leading and trailing spaces. To start an entry with
`#`, write it as `[#]`, for example `[#]private/*` for a folder named
`#private`. A missing or comment-only file has no entries, so a fresh install
enforces the baseline only.

`.gitattributes` settings such as `binary` or `-diff` do not hide content:
the hook reads the staged diff with `git diff --text`, so files Git treats as
binary are scanned as text too.

While it scans, the hook writes the staged diff, the added lines and the
matched text to a scratch directory, `perimeter-scan.XXXXXX`, inside the
repository's Git directory (for example `.git/`). It is never inside the
work tree and is removed when the hook exits, also when the hook is
interrupted. Only a hard kill (for example `kill -9`) can leave it behind;
it is then safe to delete.

### The secrets baseline

The baseline catches:

- private key blocks (`BEGIN ... PRIVATE KEY`);
- AWS access key IDs (`AKIA` or `ASIA` and 16 more letters or digits);
- GitHub tokens (`ghp_`, `gho_`, `ghu_`, `ghs_` or `ghr_` and 36 letters or
  digits, and `github_pat_` with 22 or more characters);
- Stripe keys (`sk_live_`, `sk_test_`, `rk_live_` or `rk_test_` and 16 or
  more letters or digits);
- Slack tokens (`xoxb-`, `xoxp-` and the other `xox?-` forms);
- Google API keys (`AIza` and 35 more characters);
- bearer tokens (`Bearer` and 20 or more token characters, as in an
  `Authorization` header);
- passwords inside URLs (`scheme://user:password@host`);
- credential assignments: a key, then `:`, `=` or `=>`, then a value.
  - The key contains `password`, `passwd`, `pass`, `pwd`, `api key`
    (`api_key`, `api-key`, `apikey`, `API key`), `secret` or `token` in any
    case, alone or inside a longer name such as `GITHUB_TOKEN`, `apiKey`,
    `DB_PASS`, `client_secret` or `aws_secret_access_key`. After the keyword
    there may be nothing, a plural `s` or digits (`access_tokens`,
    `TOKEN2`), or a suffix that contains a credential word (`key`, `id`,
    `secret`, `token`, `pass`, `password`, `passwd`, `pwd`, `value`), as in
    `secretkey` or `secret_key_base`. Any other suffix makes it a setting,
    not a credential: `token_model`, `token_encoding`, `token_expiry`,
    `password_manager`, `secret_santa`, `tokenizer`, `secretary`. `pass` and
    `pwd` must start a word (`db_pass`, `DB_PASS` and `dbPass` count;
    `bypass`, `compass` and `dbpass` do not).
  - Quotes around the key or value (JSON, YAML, PHP, shell `export`) and
    Markdown bold (`**API key:**`) are allowed.
  - The value counts only when it is at least 6 characters long and
    contains one of `_ + / = @ # $ % & * ~ ^` or both a letter and a digit.

It does not catch, on purpose, so prose, notes and settings stay
committable, credential-assignment values that are:

- only digits (`token_limit: 128000`), only letters and sentence punctuation
  (`The secret: consistency.`), or shorter than 6 characters
  (`token = None`, `password: true`);
- variable references (`$PASSWORD`) and placeholders (`<your-token>`);
- wiki links and lists (`[[Concepts/Tokenization]]`, also in quotes);
- `http://` and `https://` URLs (`Token: https://github.com/settings/tokens`);
- code: anything with `(` (`get_token()`) and dotted names
  (`settings.OPENAI_API_KEY`, `self._secret`);
- email addresses and ISO dates (`2026-12-13T10:00Z`);
- file paths starting with `/`, `./`, `../` or `~/`.

It also misses real secrets that fall into those gaps, such as a password
made only of letters, a passphrase whose first word is short, a password
that contains `(` or looks like an email address, a credential under a key
with another suffix (`password_hash`), a credential written without `:`, `=`
or `=>`, and token formats it does not know. A URL with `user:password@` is
caught by its own rule even where the assignment rule skips the URL. Add a
pattern to `perimeter-patterns.txt` for formats you use.

When a commit is blocked, the hook prints the file and line number and the
name of the pattern (`baseline aws-access-key-id`,
`baseline github-token` or `perimeter-patterns.txt line 7`). It never prints the matched value.

### Failing closed

- A pattern or whitelist line that this system's `grep -E` rejects, or a
  whitelist line that matches empty text or a one-character text, blocks
  every commit, with the file
  and line number of the bad entry, until it is fixed. `--apply` refuses to
  install over invalid configuration and `--check` reports it.
  `perimeter-paths.txt` holds globs, so it is only checked for being a
  readable file.
- If `grep` or any helper command (`awk`, `cut`, `wc` and the like) fails
  while scanning, or the staged diff cannot be read, the commit is blocked.
- If the configuration directory recorded at install time no longer exists
  (for example the vault was moved), both hooks block. Re-run the installer.

### Writing portable patterns

Use POSIX extended regular expressions: bracket classes such as `[0-9]` and
`[[:space:]]`, `{n}` repetition, `|` alternation. GNU escapes such as `\b`,
`\w` and `\s` behave differently or fail with BSD and macOS `grep`. The hooks
run `grep` with `LC_ALL=C`, so classes match ASCII only.

## Air-gap

With `.vault-meta/perimeter-airgap` present, `pre-push` blocks every push.
Delete the file to lift the air-gap. The pre-push hook does not scan the
commits being pushed.

## What it does not cover

Git runs `pre-commit` only for `git commit`. The perimeter does not see:

- `git commit --no-verify` or `git push --no-verify`. This is the intended
  way to bypass it once on purpose.
- Any repository where `core.hooksPath` is set to another directory after
  installation.
- Commits Git creates without running `pre-commit`: merge commits that
  `git merge` completes by itself, rebases, cherry-picks, `git am`, and
  plumbing such as `git commit-tree`.
- claude-obsidian's own Git checkpoints. They are written with
  `git commit-tree` and `git update-ref` and run Git with `core.hooksPath`
  pointed at the null device (`claude_obsidian/checkpoint.py`), so no hook
  runs for them.
- Anything already in history, in other clones, or synced outside Git.
- Sensitive data that matches no pattern. Pattern scanning catches
  well-formed identifiers; it misses names, addresses, reformatted numbers
  and real data presented as an example. Use path globs for whole folders
  that must never be committed.

Everything runs locally. The hooks make no network requests and read no
credentials.
