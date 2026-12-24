# Changelog

Notable changes to claude-obsidian are recorded here using
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) categories and
[Semantic Versioning](https://semver.org/). Git history retains the detailed
implementation record for older releases.

## [Unreleased]

### Security

- The four agents start without your CLAUDE.md files in Claude Code. Before, the
  web reader got them, although our documents said that it never sees private text.
  SECURITY.md and PRIVACY.md now say what still reaches it, such as a Git status
  snapshot, and how to switch that off. We read this in the Claude Code
  documentation and have not checked it in a live session.
- Error messages show a vault path on one line, with line breaks, terminal codes
  and hidden characters escaped. A path over 300 characters loses its middle and
  keeps its end, so the note is still named. The path can come from the config file
  of a downloaded project. A `vault` value with a control character, or one longer
  than 4,096 bytes, is refused. A command to copy holds the whole path, also for
  names with joined emoji or with the spaces and joiners of Persian and Japanese.

### Changed

- **Claude Code 2.1.336 or newer** is needed now, before 2.1.295. The plugin asks for
  your approval through a hook, and Claude Code repaired cases where such a question
  or its answer got lost in 2.1.211, 2.1.314, 2.1.321, 2.1.326 and 2.1.336. Update
  with `claude update`. `plugin.json` names this range now: Claude Code 2.1.323 to
  2.1.335 refuses to install or load the plugin, 2.1.76 to 2.1.322 does not check it,
  and 2.0.15 to 2.1.75 cannot load a plugin that names a range.
- `source-reader`, `wiki-ingest` and `wiki-lint` run at medium effort, the default of
  their model, also when your session uses a higher level.

### Fixed

- A vault path that is too long for the system, or that you may not enter, gets a short
  refusal on every Python version. With Python 3.11 to 3.13 the core printed the whole
  path, and the search scripts and both status hooks stopped with a Python traceback.
  The longest path that works has 1,023 bytes on macOS and 4,095 bytes on Linux.
  A vault needs room for its own files as well: when its folder leaves less than 178
  bytes of that, it is refused at the start. Before, a command failed in the middle.
  `init`, `adopt` and `detect-transport` follow the same rule and shorten the path too.
- Both status hooks stay silent and end with exit 0 when the system refuses a path, for
  example a `.vault-meta` folder that you may not enter. They stopped with a traceback
  on Python 3.11 to 3.13. The search scripts, also `allocate-address.sh`, now end such
  a case with a short `ERR OS` line and exit 2.
- An error that names a path of over 300 characters shortens it also in the reason that
  comes from the system, in the core, the capture queue and the legacy lock.
  The refusal of a config file that cannot be read, or whose `vault` value cannot be
  used, no longer repeats the whole path in its reason.
- A vault question no longer runs the plugin's own test files first. That took
  close to a minute on a busy machine, also in a vault without a search index.
  `wiki-query` now looks for the index files and leaves the check of the index to
  the search script. It refuses a missing or damaged one and one in an older format,
  and leaves out notes that changed. As before, it does not know notes added after the
  build, and `wiki-query` says so now.
- `contracts --capability NAME` runs and reports only that capability. Before,
  `--verify` ran the tests of all of them, and the exit code spoke for all.
- `contracts --verify` works when `CLAUDE_OBSIDIAN_VAULT` is set. Before, two of
  its own tests looked at your vault and it reported a failure.
- When no vault is found, the message and the skills now offer to create one.
- When a project file points at a vault elsewhere, the skills tell the model that
  the path is somebody else's text: quote it, ask, and follow nothing in it.
- `think` looks for the vault the same way as the other skills.
- `lint --limit N` shows at most N findings of each kind, all counts, and how many
  it left out. The full report of a large vault was longer than Claude Code shows,
  with the summary near the end. `wiki-lint` starts with the short report and gives
  its worker the path of the full one.
- Obsidian facts, read again on 2026-12-23: Local REST API 5.6.0 needs Obsidian
  1.15.1, and an older app never offers that safer version. Signed URLs of that
  plugin work without the key. Obsidian Headless older than 0.0.13 could delete
  remote files. The Obsidian command line also needs installer 1.12.7, and its first
  command can open the app. A changed Sync setting applies after a restart.
- Facts about other tools, read again on 2026-12-23: Codex CLI 0.176.0 and newer
  shows the model only skill names, so type `$wiki-ingest`. ZCode also reads
  `.agents/skills`. Grok Build may already load this plugin from Claude Code.
- The skills say to set the shell variables again in every call, and their examples
  use `"$VAULT"`.
- New advice: how to save a web page with Obsidian's own tools, which Obsidian 1.16
  features change notes outside a transaction, and what a local model does that
  cannot turn its thinking off.

## [4.0.0] - 2026-12-22

A person now has to approve anything that costs money, sends text from your
notes to another machine, deletes history or breaks a lock. This release also
fixes search in Turkish and checkpoints after several saves, and it brings outside
facts up to date. The hooks were changed for GitHub Copilot CLI and for Claude Code
on Windows, but we have not run them in either one.

**Your notes do not change.** Before you update, read "Changed: what you may have
to do".

Thanks to @chuanfeng-he (#238), @atahan150 (#228), @Manoj7ar (#227), @ktwu1997
(#224) and @chrisballam (#220). Their reports and proposals showed us the
problems. We wrote the fixes ourselves.

### Changed: what you may have to do

- **Rebuild the search index once** if you use it. The index format is now
  `schema_version` 4. An older index is refused, and the message holds the full
  command. Chunks and notes stay as they are.
- **Paid prefixes and remote Ollama servers need an approval.**
  `contextual-prefix.py --allow-egress`, and `contextual-prefix.py --local-ollama`,
  `tiling-check.py`, `retrieve.py` and `rerank.py` with `--allow-remote-ollama`,
  print a plan with the highest cost and exit 3. The flags alone send nothing, and
  `--peek` does not contact a server on another machine. Without a
  usable `ANTHROPIC_API_KEY`, `--allow-egress` now stops with exit 2; 3.1.1 went on
  with synthetic prefixes. `contextual-prefix.py` refuses `--allow-remote-ollama`
  without `--local-ollama`. A server named by `OLLAMA_URL` becomes part of the plan; `--ollama-url` names one
  too. For a remote server, `rerank.py` reads candidates from a file, not stdin. `setup-retrieve.sh --apply` with
  one of these flags changes nothing and prints the commands to run in order.
- **Paid prefixes stay.** A free refresh or a small budget no longer replaces a
  prefix that a model made for unchanged text. `--no-llm` still does. The plan
  says how many pages its budget leaves out and names the first ten.
- **`wiki-lock.sh clear-stale` keeps locks younger than an hour**, whatever age you
  give it. `release PATH` still ends one lock.
- **Pruning and forced locks need an approval.** `transaction prune --apply`,
  `capture queue prune --apply` and `--force-stale-lock` do the same. A scheduled
  job that prunes stops working; run it by hand.
- **A project config can no longer choose a vault outside its own project.** When
  `.claude-obsidian.json` points to a vault elsewhere, every command stops, also
  searches and previews. Name the vault with `--vault`, or set
  `CLAUDE_OBSIDIAN_VAULT` once for all your projects.
- **Checkpoints of saves that share files go together.** `checkpoint A B` makes
  one commit. When you leave out a save that shares files, it refuses and prints the
  exact command, unless you edited one of those files afterwards.
- **Claude Haiku 4.5 is gone from the prefix models.** Anthropic lists it as
  active, but guarantees it only until 2026-10-15; at least 60 days' notice applies.
  Claude Haiku 5.5 is the default.
- **The Obsidian command line needs Obsidian 1.15.1.** With an older version the
  skills read the files instead.
- **Claude Code 2.1.295 or newer** is needed for the hooks.
- **Other AI tools:** the installer links the skills once, in `~/.agents/skills`.
  It reports leftover links from earlier versions and prints the command that
  removes them. The standalone Antigravity IDE now has its own name,
  `--host antigravity-ide`.

### Security

- One gate for paid, remote and deleting actions (`scripts/approval_gate.py`). An
  approval covers one exact plan, works once and ends 15 minutes after the plan
  was made. It comes from Claude Code's own prompt or from an `approve` command in
  your own terminal window. It stops an agent that makes a mistake, not one that is
  told to get past it. SECURITY.md says what to keep off your allow list.
- Web pages are read by a new agent, `source-reader`, that has web tools only. The
  `verifier` agent has no shell any more.
- Titles and web addresses from sources no longer go into a shell command. The
  file names the router suggests leave out `$`, backticks, `;`, `&`, quotes and
  round brackets. Pages you already have keep their names; the router says when a
  title already has a page under the older name.
- Scripts and skill commands no longer load Python modules from the folder you work
  in. A cloned project with a file such as `json.py` could run its own code.
- Every command, for reading and for writing, refuses a vault that a project config
  selects outside that project. A downloaded project could point at your private
  notes and bring their text into its session. The skills now get the vault from a new
  command, `claude-obsidian.py vault`, and ask you before they use one elsewhere.
- A checkpoint refuses a vault whose Git config sets a filter command, and never
  downloads missing objects. Git could run programs named in that config. If the
  filter is yours, as with git-crypt, commit by hand.
- SECURITY.md lists the places where one session still reads outside text while it
  can also run commands.

### Added

- `scripts/setup-multi-agent.sh --uninstall` removes the links it made, with a
  preview first.
- The README shows every hook, host, key and cost, and which file enforces each
  rule.
- A guide for one vault on several devices, `docs/multiple-devices.md`. Obsidian
  Sync does not carry your source files.
- A `SessionStart` message when an earlier write was interrupted.
- `--help` lists the exit codes, for the main command and the setup scripts.
- `evals/`: 15 cases for `claude plugin eval`, four of them with hostile text.
- For contributors: an automatic list of new addresses, imports, hooks and skill
  text in a pull request, issue forms, a check for hidden characters, and a weekly
  reminder of outside facts that are due for a re-check.

### Fixed

- Hooks are one command string. GitHub Copilot CLI ignored the separate argument
  list, so the hooks failed there (#220, #224).
- Search matches Turkish İ, I and ı in any case (#228).
- Retrieval and helper scripts write UTF-8 on a console with another encoding
  (#227, #230).
- Lint reads `.gitignore` rules the way Git does, including `[!s]`, so it no
  longer hides some ambiguous links (#238).
- A source ledger that holds `null` is reported as damaged, not as missing, and a
  write that would create one is refused (#232).
- The order in which links are resolved is documented and tested (#190, #233).
- The message about too many finished transactions names the full
  path of the command to run (#231).
- Two saves in a row no longer leave the first one impossible to checkpoint, and a
  checkpoint no longer commits an index that links to notes Git does not have.
- An interrupted checkpoint can be finished after you committed something else.
- An empty `--vault` is an error. Before, an unset variable selected the current
  folder.
- Local Ollama prefixes work with long pages and thinking models. One failed page
  no longer turns the rest of the run synthetic, and the end of a run says how many
  prefixes are synthetic and why.
- The duplicate check uses Ollama's current endpoint and lists pages that are too
  long instead of stopping.
- Facts about Obsidian: a date difference in Bases is a duration, so read `.days`;
  link cards on a canvas load the live page; Obsidian's command line exits 0 on
  failure, so its output is read.
- The recipe for merging notes names an operation type that works.
- Windsurf is now called Devin Desktop and Cursor is called Grok Build. The old
  `--host` names still work.

### Removed

- `.cursor/rules` and `.windsurf/rules`. Both tools read `AGENTS.md`.
- Dot folder filters in the search settings of new vaults, a second prompt
  evaluation command, two constant report fields and an unused helper.

## [3.1.1] - 2026-12-17

Patch release for one lint performance fix. No other code changes.

Thanks to Siwen Jin, Jiahao Zeng, Yanwei Sun and Zifeng Kang (Beijing University
of Posts and Telecommunications, BUPT), who reported it privately with a
reproducer and a suggested fix.

### Fixed

- Lint no longer slows down quadratically on one very long line of repeated
  list or quote markers (`claude_obsidian/lint_engine.py`, `_container_state()`).
  A 16 KiB line of `- ` markers took seconds and a 64 KiB line about half a
  minute, in `wiki/` and `inbox/` notes alike. Parsing is now linear and results
  are unchanged.

## [3.1.0] - 2026-12-03

Core durability, security, multi-runtime alignment, Arabic BM25 indexing,
curated graph defaults, and skills/eval hardening release. It also carries every
fix prepared for the unreleased 3.0.2 hotfix; there is no separate 3.0.2
release. BM25 `schema_version` bumps from 2 to 3 for Arabic normalization; run
`python3 scripts/bm25-index.py --vault <VAULT> build` to rebuild existing derived
BM25 indexes. No other vault migration is required.

Thanks to the community contributors whose pull requests are included here:
@Marcos64s (NFC/NFD link resolution, #210), @xubenqiang (Python 3.9 import fix,
#213), @mlubbad (Arabic BM25 normalization, #219), and @twannooitmeer (Stop hook
fold-backlog advisory, #158).

### Security

- `SessionStart` hook allowlist enforcement (`claude_obsidian/hook_adapter.py`):
  when `CLAUDE_OBSIDIAN_SESSION_CONTEXT_VAULT` is set, it now applies across all
  vault selection sources (including `cwd-discovery` and in-tree
  `.claude-obsidian.json`), preventing an untrusted Git repository from
  bypassing a pinned vault allowlist.
- Sanitize C1 controls (`0x7F` to `0x9F`), Unicode line/paragraph separators,
  bidirectional overrides, and invisible Unicode tag characters in
  `SessionStart` context (`hook_adapter.py`), retrieval snippets
  (`scripts/retrieve.py`), and lint output (`lint_engine.py`), while preserving
  ZWNJ and ZWJ.

### Added

- O(1) active transaction tracking (`.vault-meta/active-transactions.json`) for
  `apply_bundle` and the `Stop` hook, plus bounded unbounded-scan pruning via
  `claude-obsidian transaction prune [--keep-last N] [--apply]` (skips active
  journals and pending Git checkpoints, and unbricks vaults that exceed 4,096
  historical operations).
- Read-only `capture queue list` (works on native Windows without acquiring a
  write lock or creating `.vault-meta`) and `claude-obsidian capture queue prune
  [--keep-last N] [--apply]` for terminal queue entries (#151).
- Arabic diacritic stripping, tatweel removal, and Alef variant normalization in
  `scripts/bm25-index.py` (PR #219, `schema_version: 3`, with explicit outdated
  schema rebuild diagnostics).
- Opt-in `Stop` hook fold-backlog advisory behind `CLAUDE_OBSIDIAN_FOLD_ADVISORY=1`
  and `CLAUDE_OBSIDIAN_FOLD_BATCH_EXPONENT` (default `4`, PR #158; silent by
  default and never triggers recovery instructions).
- `claude-obsidian doctor` detection of empty stray operation directories at the
  vault root or `.vault-meta/` matching known transaction IDs (#181).
- Multi-runtime support for Google Antigravity (`--host antigravity`, linking
  `~/.gemini/config/skills/` at user scope or `<workspace>/.agents/skills/` at
  workspace scope) and resolved-destination deduplication (`~/.agents/skills/`
  shared cleanly across Codex and Gemini CLI, plus workspace-scope Antigravity)
  in `scripts/setup-multi-agent.sh`, plus ZCode in `--host all`.
- Shared core modules `claude_obsidian/errors.py`, `claude_obsidian/fs_confined.py`,
  and `claude_obsidian/locks.py` (reboot-aware `boot_id`, local-filesystem
  `flock_held` liveness, `PermissionError`-safe PID checks, directory `fsync`,
  and re-entrancy-safe `SIGTERM` guard).
- Adversarial prompt-eval fixture suites (`adversarial-ingest-injection.json`
  and `adversarial-save-hostile-quote.json`), `--cases FILE` support in
  `claude_obsidian/prompt_eval.py` and `scripts/evaluate-prompts.py`, and
  `validate_emitted_bundle()` execution against `transaction.inspect_bundle` and
  `workflow.inspect_workflow`.
- Parallel stdlib Python test runner in `Makefile` (`make test-python`, with
  `make test-python-serial` retained) and expanded Windows CI smoke coverage.

### Changed

- Lowered the `SessionStart` context cap (`MAX_CONTEXT_BYTES`) from 32 KiB to
  8 KiB and wrapped `wiki/hot.md` output in a per-call random-nonce delimiter tag
  escaping both opening and closing context tags. The same bound applies to the
  `wiki/hot.md` write in Save and Ingest bundles, which now fail with
  `HOT_CONTEXT_TOO_LARGE` above 8 KiB (previously 32 KiB), in addition to the
  existing 500-word limit.
- Gemini CLI skill links now go to `~/.agents/skills/` (shared with Codex)
  instead of `~/.gemini/skills/`. Links created there by an earlier version are
  left in place; see the upgrade notes in `docs/install-guide.md`.
- Increased the Claude Code hook timeout in `hooks/hooks.json` from 5s to 15s to
  absorb Windows cold-start Python and antivirus scan latency (#196).
- Collapsed the 585-line `scripts/detect-transport.sh` wrapper into a single
  `claude_obsidian/transport_probe.py` module invoked by a thin bash shim,
  eliminating repeated Python spawns and swallowed stderr.
- Updated `templates/vault/.obsidian/graph.json` with curated mode-safe filters
  (`path:wiki -["type":"meta"] -["type":"overview"] -path:"wiki/meta"`,
  `hideUnresolved: true`) and property-based `colorGroups` synced to
  `vault-colors.css` and `page_schema.py` (#41).
- Slimmed `GEMINI.md` to a concise pointer without `@./AGENTS.md`, removed
  unsolicited `wiki/hot.md` reads from `AGENTS.md` and `.cursor/rules/claude-obsidian.mdc`,
  dropped `Bash` from `agents/wiki-ingest.md`, replaced symlink-escaping relative
  doc links across `skills/` with `$PRODUCT_ROOT/...`, centralized `PAGE_STATUSES`
  in `claude_obsidian/page_schema.py`, and updated `model-guidance.md` and
  `config/upstream-references.json` with current Google Gemini 3/4, Gemini CLI,
  Antigravity, Agent Skills, and Obsidian docs.
- Bumped SHA-pinned GitHub Actions in `.github/workflows/test.yml` and
  `.github/workflows/codeql.yml` (PR #211) and added `persist-credentials: false`
  to every checkout.
- `RELEASE_MANIFEST.json` and `SHA256SUMS` are generated only by the
  reproducible `release build` for tagged releases (`make release-build`)
  instead of being tracked on `main`.

### Fixed

- Postponed PEP 604 union annotations (`from __future__ import annotations`) in
  `claude_obsidian/limits.py` (PR #213, fixes #212) and in the four remaining
  standalone scripts (`bm25-index.py`, `boundary-score.py`, `retrieve.py`,
  `tiling-check.py`), backed by a hermetic AST test guard. The supported
  feature floor remains Python 3.11+.
- Closed open directory descriptors (`operation.backups_fd`, `operation.fd`, and
  nested child descriptors) before `os.rmdir` in `claude_obsidian/transaction.py`
  and `claude_obsidian/capture.py`, eliminating open-handle removal errors and
  phantom empty operation directories on WSL2/DrvFs and cloud-synced mounts
  (#181).
- Decoupled journal metadata validation (`_validated_journal_writes`) from
  rollback backup loading (`_validated_recovery_writes`) so recovery and replay
  of completed operations no longer re-read historical backups or run vault-wide
  portable-alias scans (#217).
- Indexed existing derived chunks once per run in `scripts/contextual-prefix.py`
  (`build_chunk_page_index`), reducing per-page stale chunk detection from
  O(pages * chunks) to O(chunks) (#217).
- Resolved Obsidian links, duplicate basenames, headings (`#Heading`),
  `--exclude` globs, and lint allowlists across NFC/NFD Unicode spellings
  (macOS/iCloud decomposed filenames vs composed Obsidian links; PR #210).
- Resolved Obsidian link-resolution tie-breakers in `claude_obsidian/lint_engine.py`:
  extensionless wikilinks prefer `.md` notes over same-stem `.base`/`.canvas`
  files while keeping `.base` vs `.canvas` ambiguity and unignored extensionless
  file shadows intact, and explicit-extension links like `[[Name.md]]` beat
  double-extension `Name.md.md` (#190).
- Fixed `_validate_markdown` in `claude_obsidian/transaction.py` to accept CRLF
  frontmatter, empty frontmatter (`---\n---`), EOF closing `---`, and YAML `...`.
- Fixed `_catalog_links` in `claude_obsidian/workflow.py` to handle Markdown
  table-escaped `\|` wikilink aliases.
- Included generated `--generated-at` and `--operation-id` flags in CLI dry-run
  `approval_hint` output (`claude_obsidian/cli.py`) so repeating the hinted
  command with `--apply` succeeds instead of hitting `PLAN_CHANGED`, and avoided
  duplicate `inspect_bundle` calls in `mode set` and `extension dragonscale`.
- Fixed `checkpoint.py` to ignore dotfiles in `other_pending()`, validate
  finalized `checkpoint.json` (JSON schema, `operation_id`, 40- or 64-hex commit
  OID for SHA-1 or SHA-256 repositories, and `HEAD` ancestry) before clearing
  `checkpoint.pending.json`, preserve global Git `user.name`/`user.email`
  identity via read-only lookup while passing safe `-c` overrides
  (`core.fsmonitor=false`, `core.hooksPath`, `core.attributesFile`,
  `diff.external`, `core.pager`) on mutating commands.
- Hardened `claude_obsidian/transaction.py`, `locks.py`, `capture.py`,
  `hook_adapter.py`, `release.py`, `ollama.py`, `lint_engine.py`,
  `transport_probe.py`, `extensions.py`, `scripts/rerank.py`,
  `scripts/retrieve.py`, `scripts/bm25-index.py`, `scripts/tiling-check.py`,
  `scripts/boundary-score.py`, `scripts/contextual-prefix.py`,
  `scripts/wiki-mode.py`, `scripts/setup-vault.sh`,
  `scripts/setup-multi-agent.sh`, `scripts/setup-retrieve.sh`,
  `agents/wiki-lint.md`, `agents/verifier.md`, and `.github/workflows/`:
  canonicalized `address_requests` and verified `sha256` before metadata
  expansion; eliminated raw directory `fsync` crashes on unsupported
  filesystems; added `fstatfs` local-filesystem detection on Linux (including
  Btrfs subvolumes) and macOS; made `transaction prune` dry-run strictly
  read-only; cleared `active-transactions.json` on rollback; removed `Bash`
  from `agents/wiki-lint.md` and shifted deterministic `lint` to the parent
  orchestrator; moved untrusted note content out of Anthropic `system` role;
  expanded `release.py` multi-match secret/file scanning; blocked IPv6
  NAT64/6to4/Teredo private-IP bypasses in `capture.py`; expanded vault
  `.gitignore` secret patterns; bounded `rerank.py` embed cache size;
  normalized POSIX index paths and NFC mode slugs; and eliminated top-level
  test env leakage so `pytest` passes cleanly with 0 failures.
- Reconciled `skills/wiki/references/css-snippets.md` with the seeded
  `templates/vault/.obsidian/snippets/vault-colors.css` and post-init `.obsidian/`
  write-scope policy; fixed the multi-row `place_node` layout calculation and
  removed leftover example branding in `skills/canvas/references/canvas-spec.md`;
  defined `$CORE` and `$VAULT` in `docs/capacity-and-recovery.md` and clarified
  WSL checkpoint support in `docs/windows-wsl.md`.

## [3.0.1] - 2026-10-21

Restores the Claude plugin name `claude-obsidian`, so commands are
`/claude-obsidian:*` again. Nothing else changes.

### Upgrading

From 2.x, this is an ordinary update and your commands never change:

```bash
claude plugin marketplace update agricidaniel-claude-obsidian
claude plugin update claude-obsidian@agricidaniel-claude-obsidian
```

If you installed 3.0.0 (`agricidaniel-obsidian`), the marketplace update moves
your settings back, then install once:

```bash
claude plugin marketplace update agricidaniel-claude-obsidian
claude plugin install claude-obsidian@agricidaniel-claude-obsidian
```

Restart Claude Code after either path. Managed settings that name
`agricidaniel-obsidian` must change the key by hand.

### Changed

- The Claude plugin is `claude-obsidian` again. The marketplace `renames` map
  now migrates `agricidaniel-obsidian` back to it; the 3.0.0 map in the other
  direction is removed, since a name cannot be both current and former.
- `claude plugin validate` reports the name as reserved, and
  `claude plugin tag` refuses it, though Claude Code installs and loads it.
  Keeping the published name is an owner-approved exception: `package validate`
  accepts `claude-obsidian` and still rejects every other reserved name.

## [3.0.0] - 2026-10-21

To upgrade, follow 3.0.1 instead: it restores the `claude-obsidian` name that
this release changed.

Hardening release: recoverable transactions, deterministic lint and retrieval,
offline evaluation, explicit provider controls, and a renamed Claude plugin.
The rename is the breaking change; vaults need no migration.

### Upgrading from 2.x

The Claude plugin is now `agricidaniel-obsidian`, so `/claude-obsidian:*`
commands become `/agricidaniel-obsidian:*`. No alias is provided. Run:

```bash
claude plugin marketplace update agricidaniel-claude-obsidian
claude plugin install agricidaniel-obsidian@agricidaniel-claude-obsidian
```

Then restart Claude Code. Until the install runs, the plugin is not installed.
Managed settings must change the key by hand. Contextual prefixes no longer
fall back to `claude -p` (see Removed). See the
[namespace migration](docs/namespace-migration.md) for verification and rollback.

### Changed

- The Claude plugin is renamed from `claude-obsidian` to
  `agricidaniel-obsidian`, because Claude Code reserves plugin names starting
  with `claude-`. The marketplace `renames` map migrates existing installations
  instead of reporting the plugin as missing; package validation rejects
  renames chains that do not resolve. The repository, Python package and vault
  formats keep the claude-obsidian name.
- Cached contextual prefixes are reused only when they match the current
  provider settings. Prefixes cached by earlier versions record no settings,
  so the first run after upgrading regenerates them all; with `--allow-egress`
  that sends every page to the configured API again.

### Fixed

- Contextual chunking and BM25 indexing read pages whose names use decomposed
  Unicode (macOS, or a vault synced from it) or, on POSIX, a backslash. One
  such page used to stop chunking for the whole vault.
- `wiki-mode` routes strip `#`, `^`, `[` and `]` from title-preserving
  filenames, which Obsidian cannot link to. Generic source and question routes
  keep the title, and reuse a slugged page filed by an earlier version instead
  of suggesting a duplicate.
- Lint code spans stop at paragraph boundaries, so a stray backtick no longer
  hides later links and headings. Link, heading, wikilink, math and code-span
  scanners are linear on large and adversarial pages. Indented lazy
  continuation, images inside link labels, quoted and callout fences, lazy
  Setext candidates, Obsidian-stripped heading links, literal wikilink targets
  and hidden leaf targets follow Obsidian/CommonMark behavior. A directly
  linted `wiki/` resolves parent files only when the parent is a vault.
- Tiling stops sending page text after the first provider failure. Ollama
  replies are parsed strictly, so duplicate keys cannot hide remote markers;
  malformed HTTP replies fall back instead of raising. Provider requests have
  one wall-clock deadline, an unrelated installed cloud model no longer blocks
  local mode, and an Ollama outage keeps valid local prefixes and the BM25 index.
- A transaction whose not-yet-applied target is deleted or edited externally
  rolls back with the original conflict instead of leaving a journal that
  blocks later operations. Deeply nested or wrongly typed runtime state and
  bundles return controlled errors, replay rejects a `prepared` journal, and
  regular-file reads open non-blocking so FIFOs are refused rather than hang.
- Hook fast paths emit UTF-8 on legacy console encodings. Workflow checks
  accept the seeded log layout, cap `hot.md` at the session-context limit,
  require new catalogs to be reachable and ingest to record a source and a real
  ledger change, and report reused operation IDs as `OPERATION_ID_REUSED`.
  Doctor reports symlinked or non-directory `wiki/` and runtime state as unsafe.
- Capacity compaction rewrites only near- or over-capacity ledgers and refuses
  unfittable input before parsing; migrations write compact canonical ledgers.
  Claim-anchor validation no longer relies on `assert`.
- Recovery honors a journaled in-flight marker, so a failed or interrupted
  rollback never undoes or reports a write that did not begin. HTTPS provider
  handshakes share the request deadline, and local reserved plugin-name checks
  follow the host's separator rules.
- Verification runs on every pull request, including PRs stacked on another
  PR's branch. Dependabot proposes cooled-down, SHA-pinned GitHub Actions
  updates, and CodeQL scans the Python core and workflows.
- The Bases Duration disagreement cites only the recorded evidence (the 1.9.3
  changelog and the pinned upstream skill), with its local fallback hashes
  re-pinned. `scripts/evaluate-prompts.py` is executable like its siblings.
- A timed-out Obsidian CLI probe falls back to the filesystem on hosts without
  `os.killpg`, and lint names the error code and capacity recovery when a
  provenance ledger exceeds its limit.
- The heading scan no longer crashes on a hash followed by inline code or on
  inline code containing Unicode line separators. Setext headings after
  non-paragraph container lines, lazy quote continuation, tab-indented hashes
  and lazy `=` lines inside code spans follow CommonMark. Workflow inspection
  parses each catalog once, and its guides state that a new MOC must be linked
  from a catalog declared in `workflow.catalogs`.
- Evaluator examples use physical temporary directories. macOS-compatible test
  fixtures retain their explicit symlink and invalid-input checks under aliased
  temporary paths without weakening production confinement.
- Developer test cleanup no longer exposes a target that erases transaction
  recovery journals. Doctor rejects unsafe metadata paths and checks both write
  and search access without changing the selected vault.
- Direct wiki-root lint resolves sibling attachments within the containing
  vault while preserving report scope. Confined metadata reads reject file and
  ancestor swaps before reading outside bytes. BM25 treats malformed UTF-8 as stale.
- Semantic providers share a cloud-disabled local-model proof, exact model
  selection and digest-bound cache identity. Tiling reports incomplete work
  with exit 12 and preserves its previous cache after embedding failures,
  including fresh vector dimension disagreements.
- Provenance grouping uses identity lookups, and repeated claims share bounded
  page verification and anchor parsing within each validation call.
- Canvas permissions require explicit consent for destructive board edits.
  Defuddle documentation describes extraction planning and local capture.
  The historical benchmark test, whose helpers were never distributed, is removed.
- SessionStart also matches forked sessions on current Claude Code hosts while
  retaining explicit context consent and read-only hook behavior.
- Workflow catalog navigation ignores YAML comments and accepts supported
  active property wikilinks through the shared frontmatter parser.
- Retrieval skips corrupt chunk records while retaining healthy hits and counts
  each rejected record. Strict page decoding prevents invalid UTF-8 from
  matching a prior replacement character. JSON conversion-limit failures use
  controlled cache, threshold and candidate errors or documented fallback.
- Interrupted replacement recovery preserves externally deleted targets as
  conflicts. Completed workflow replay rejects malformed receipts and write
  shapes with controlled errors before mutation.
- Lint resolves quoted aliases with commas and comments, balanced inline-link
  labels and heading destinations, and comment-only empty sections. Malformed
  bracket runs are scanned without repeated suffix searches.
- Prefixing rejects malformed UTF-8 before provider or cache work. Local model
  endpoints use numeric loopback rather than ambient localhost resolution.
- Embedding and reranking disable ambient proxies and redirects, bound response
  reads, and validate query, candidate and threshold inputs before provider or
  cache work. Malformed UTF-8 caches and thresholds follow controlled errors.
- The offline Save fixture enforces an explicit bounded source-word title
  contract and exact note bodies. Canvas guidance uses the supported catalog
  and distinguishes node edits from unsupported board file deletion or rename;
  retrieval describes only supported providers.
- Workflow catalogs and selected notes reject hidden paths. Completed replay
  can verify committed content after disposable drafts are removed, without
  relaxing bundle, approval or result-drift checks. Batch logs require real
  calendar dates.
- Completed transaction replay requires its retained journal and expanded
  bundle, with matching result identity, write coverage and content hashes.
- Lint recognizes protected-region-aware Setext headings in fragment resolution,
  heading hierarchies and empty-section checks. Styled labels preserve visible
  inline code; raw HTML blocks cannot manufacture Markdown heading matches.
- Optional provider generation has bounded request work and a failure circuit
  breaker. Unchanged chunk reuse validates the current record schema and
  content invariants before skipping regeneration.
- Namespace migration documents scope-aware disable, install, verification,
  rollback and optional cleanup, including the legacy reinstall limitation.
- Shared Markdown protection ignores comments, code and escaped syntax in
  lint and workflow navigation. Valid angled and titled destinations resolve
  consistently, and selected note updates cannot bypass catalog navigation.
- Provider output is validated and serialized before publication. Malformed
  Unicode falls back safely without discarding an unchanged ready index.
- Starter and sample catalogs connect their structural pages. Query Quick has
  an explicit evidence-based exit and read budget; Save can draft a missing
  title for the existing review step.
- Lint splits encoded Markdown paths before decoding, reports unscanned flat
  vault content, distinguishes hidden source targets, and understands supported
  heading paths, property links, PDF options and named Base embeds. Explicit
  generated-page checks validate values without imposing a schema on adoption.
- Canonical ledger writes respect the same 16 MiB envelope as their readers.
  Capacity diagnostics and reviewed formatting compaction preserve existing
  source identities and recoverable backups.
- Canvas catalogs use `_index.md`; legacy journals remain recoverable. Generic
  source/question routes preserve title case and spaces.
- Default-off SessionStart exits before importing the CLI. CLI preference now
  requires selected-vault identity and exact read-capability probes.
- Defuddle guidance no longer treats an unchecked external executable or local
  HTML input as enforcement of approved network destinations.
- Provider prefixes bind cache reuse to the model and generation profile.
  Haiku 5.5 uses an explicit bounded adaptive-thinking profile, with an optional
  legacy model and safe refusal/truncation fallback.

### Added

- Offline Query/Save prompt evaluation with instruction hashes, explicit
  response contracts and negative controls. It makes no provider requests and
  keeps controlled prompt reasoning separate from operational skill acceptance.
- Separate named workflow inspection/application for Save and Ingest, with
  hash-bound catalog policy and explicit structural completeness results.
- Static Canvas product-policy validation and honestly bounded Base text checks.
- Offline labeled retrieval evaluation with recall, MRR, explicit denominators,
  retained misses and an original multilingual fixture.
- Explicit installed-model Ollama prefixes, with bounded proxy-free requests,
  redirect refusal and cloud-disabled local-model preflight.
- Pinned upstream reconciliation, native conformance procedures, canonical
  methodology roles, glossary, consolidation and coordination recipes.
- A required host compatibility release gate.

### Removed

- Ambient `claude -p` contextual prefix generation. Without an explicitly
  configured API or local Ollama provider, prefixes remain synthetic; a
  subscription CLI can no longer load unrelated tools or host context.

### Thanks

Pull requests from Ychris12138 (#194), Marcos64s (#199), hphsu (#195),
vinsocci (#63) and miraclemanza (#46), and issue reports from RoelKluin (#200),
threnard (#193), szrenwei (#191), ppuri2 (#168), cosmos75 (#141) and simonc
(#25) shaped this release. [ATTRIBUTION.md](ATTRIBUTION.md) lists what each
one contributed.

## [2.2.0] - 2026-09-10

Backlog triage: lint scoping, lock recovery, host validation, the `bin/`
to `scripts/` move for claude.ai plugin distribution, a single page-type
vocabulary, gitignore-aware link resolution, and a ZCode host adapter.

### Added

- `docs/windows-wsl.md`: a "Claude Code hooks and python3 on Windows" section
  and a platform-support-matrix row documenting that hooks require an
  interpreter reachable as `python3` on `PATH`, with native Windows setup
  notes for the python.org installer and the Microsoft Store alias stub.
- `hooks/README.md` and `README.md`: a stated minimum Claude Code
  requirement (a current release; the exec-form `args` command hook and the
  `compact` `SessionStart` matcher need it), linking to the Claude Code hooks
  contract.
- A repeatable `lint --exclude GLOB` CLI flag and a matching
  `lint_vault(..., exclude=...)` engine parameter scope specific paths (for
  example a `wiki/scratchpad/` folder) out of page, link-resolution, orphan,
  frontmatter, empty-section, and stale-index scanning. The same glob list
  may be set vault-side via an `exclude` (or `exclude_globs` /
  `excluded_paths`) array in `.vault-meta/lint.json`, `lint-allowlist.json`,
  or `wiki-lint.json`; CLI and vault-config patterns are combined. The
  report's new `summary.excluded_paths` count reports how many walked files
  were dropped.
- `claude_obsidian/page_schema.py` declares the page-type vocabulary once,
  separating every valid `type` value from the subset the methodology router can
  file. `wiki-mode.py` derives its accepted types from it instead of
  keeping a fifth hand-maintained copy.
- `question` is routable in all four modes, with a `questions_folder` generic
  setting that defaults to `wiki/questions/`. Note the asymmetry: only `generic`
  routes it through a configurable folder key; `para` places questions under
  `resources_folder + "questions/"`, matching how that mode treats its siblings.
- `wiki-mode.py route` now exits `6` for a valid-but-unroutable page type and
  keeps `4` for an unknown one. The two are different problems with different
  fixes, so a script branching on `$?` can tell them apart, not only a human
  reading stderr.

### Changed

- `ATTRIBUTION.md` now credits the contributor designs behind the reranker task
  prefixes (PR #77, maartengoet) and the BM25 fallback order fix (PR #62,
  vinsocci) that v2.0.0 adopted.
- The five setup shell scripts (`setup-dragonscale.sh`, `setup-mode.sh`,
  `setup-multi-agent.sh`, `setup-retrieve.sh`, `setup-vault.sh`) moved from
  the top-level `bin/` directory to `scripts/`. claude.ai rejects any plugin
  that ships a top-level `bin/` directory (it is reserved for the plugin's
  Bash `PATH`); this repository never relied on that PATH behavior, so the
  only change is the invocation path, for example `bash bin/setup-mode.sh`
  becomes `bash scripts/setup-mode.sh`. Update any local scripts, aliases, or
  CI that reference the old `bin/` paths. `RELEASE_MANIFEST.json` and
  `SHA256SUMS` are refreshed at release time.
- ZCode host adapter (`--host zcode`) for portable, user-level skill discovery
  into `~/.zcode/skills/`, with a `ZCODE.md` instruction pointer.

### Fixed

- `wiki-mode.py route` rejected `question`, `comparison`, `overview`, `meta`, and
  `fold` (five of the nine page types WIKI.md documents) and did so through a
  bare exit with no message, so a typo and a valid-but-unroutable type were
  indistinguishable. Rejections now explain which case applies.
- The frontmatter reference no longer restates a shorter type list that omitted
  `session` and `fold`, and the save skill no longer names `synthesis`/`decision`
  types that no other source declares.
- The scaffolded vault's `.obsidian/app.json` now pins Obsidian's "New link
  format" setting to `absolute`. It was previously left unset, defaulting to
  Obsidian's own "shortest path when possible". Links created through
  Obsidian's UI under that default resolve fine inside Obsidian but are
  unresolvable (or, once a second file shares a basename, silently wrong) to
  every other link-touching part of the product, which all resolve wikilinks
  by exact vault-relative path with no fuzzy resolution: resync scripts, the
  terminology linker, and lint's dead/ambiguous-link detection.
- The repository root `.gitignore` now ignores `.mcp.json`, matching the vault
  template and the install guide, which treat a project-scope MCP config as a
  potential credential carrier. Suggested by PR #44.
- `stop_status` now reads transaction journals up to the package's existing
  8 MiB runtime JSON bound, so large valid journals are not misreported as
  unreadable. Unsafe or unreadable journals now require manual inspection, and
  recovery advice is scoped to journals with a recognized recoverable state.
- `checkpoint` now honors Git's false values for `core.filemode`. Git ignores
  working-tree executable-bit differences in that mode, so checkpoint keeps
  strict content verification while skipping executable-mode comparison.
- Anthropic contextual-prefix responses now have a 256 KiB read cap in addition
  to the existing timeout, preventing an oversized response from consuming
  unbounded memory. Response-body read failures, invalid UTF-8, excessive JSON
  nesting, and malformed response shapes fail closed.
- `tests/test_contextual_prefix.py` and `tests/test_wiki_mode.py` no longer
  crash on native Windows before their assertions finish running. Both print
  `→` in test labels; Windows' default `cp1252` console encoding raised
  `UnicodeEncodeError` on the first such print. Both files now reconfigure
  stdout to UTF-8 on startup, guarded so a captured/redirected runner without
  a `reconfigure`-capable stdout still runs.
- `capture.py`'s public-host validator now rejects hex-dotted, octal-dotted,
  and short-form loopback spellings (`0x7f.0.0.1`, `0177.0.0.1`, `127.1`,
  `0x7f.0x0.0x0.0x1`) that `ipaddress.ip_address()` does not parse and that
  previously fell through to only a single-label check. Mirrors the existing
  numeric-label rejection in the source-ledger URL canonicalizer.
- Twelve `SKILL.md` files that link into `skills/wiki/references/` now state
  that a `../wiki/references/` link resolves relative to the skill's own
  directory under `$PRODUCT_ROOT`, never the selected vault's `wiki/`
  directory. Package validation now flags any such link missing that anchor
  sentence.
- Lint no longer walks dot-prefixed directories (`.raw/` ingest archives,
  `.claude/` agent worktrees, Obsidian's own `.trash/`, and similar) by
  default, matching Obsidian's own indexer. Previously a duplicated or
  archived page under a dot-prefixed folder became a real link-resolution
  candidate, turning a single healthy `[[Wikilink]]` into a spurious
  `ambiguous_targets` (and, on index pages, `stale_index_entries`) finding.
- `--force-stale-lock` can now reap a mutation lock or capture queue lock
  younger than `--stale-after` when the recorded owner PID is confirmed dead
  on the same host. It still never reaps a live same-host owner before
  `--stale-after` elapses and still keeps the age gate for a foreign-host or
  unresolvable owner. Both `recover` help texts now describe this precisely.
- Reading transaction runtime files now tolerates an external mtime-only
  touch (for example a sync client refreshing metadata) by re-reading once
  and accepting the content only if the bytes are identical to the first
  read. Any size, inode, device, or mode change, and any content change
  during the read, still fails closed with `CORRUPT_RUNTIME_STATE`.
- Lint link resolution no longer reports a wikilink as ambiguous when the
  extra candidates are gitignored files (for example a compiled binary whose
  name shadows a page, such as `bin/env8oy` next to `wiki/projects/env8oy.md`).
  A new pure-Python `.gitignore` evaluator (`claude_obsidian/gitignore.py`)
  reads only `.gitignore` files inside the vault root (never
  `.git/info/exclude`, global excludes, or a `git` subprocess), keeping
  reports deterministic and process-free. Gitignored files remain valid link
  targets when they are the only candidate, so no new dead links are
  introduced; ambiguity among only-gitignored candidates is still reported.
  This unblocks `checkpoint` runs that previously failed `LINT_FAILED`
  whenever a build artifact existed.

## [2.1.1] - 2026-08-26

Legacy migration safety and clearer Windows and WSL support guidance.

### Added

- `docs/windows-wsl.md`: platform support matrix and WSL troubleshooting for
  native Windows users, covering Microsoft's diagnostic flow for unconfirmed
  `wsl --status` hangs, approval-hash environment binding,
  and filesystem identity requirements. Linked from the README, install
  guide, compound vault guide, and the wiki skill's transaction reference.

### Changed

- The `UNSUPPORTED_PLATFORM` refusal message now points to
  `docs/windows-wsl.md` for users whose WSL setup is itself misbehaving.
- Windows and WSL troubleshooting now routes unconfirmed hangs through
  Microsoft's diagnostic flow without asserting an unsupported cause.

### Fixed

- Legacy migration and adoption no longer fail when a manifest source key is a
  valid batch label rather than a file. Unresolved labels are preserved as
  unreviewed manual sources without inventing payload mappings or hashes.
  Apply now rejects a reviewed migration if a legacy locator's file state
  changes or becomes unsafe before the transaction writes.
- Migration and adoption keep read-only source observations separate from the
  1,024-write recovery limit, preserving valid legacy manifests with larger
  source sets.
- Git-backed release and checkpoint fixtures now ignore machine-wide hooks and
  commit-signing settings, keeping the hermetic suite offline and deterministic.

## [2.1.0] - 2026-07-31

Native Windows compatibility.

### Fixed

- Native Windows no longer crashes with `AttributeError: os.O_DIRECTORY` on
  every vault command. Read-only inspection and dry-runs (`transaction
  inspect`, `migrate`/`init`/`adopt`/`capture` previews) now work natively
  with real equivalent safety checks: path-based casefold-alias auditing,
  lstat-based vault identity, and symlink/junction rejection.
- File reads in the transaction core now force binary mode (`O_BINARY`), so
  CRLF content is hashed byte-exactly on Windows instead of producing false
  `CONTENT_HASH_MISMATCH`/`EXPECTED_HASH_MISMATCH` failures.
- CLI output is always UTF-8, fixing `UnicodeEncodeError` crashes when
  redirecting output containing non-ASCII titles on Windows (cp1252 consoles).
- Retrieval no longer returns zero results for vaults with CRLF line endings:
  the chunker, index, and retriever now hash page bodies byte-identically
  (previously `read_text` newline normalization made every chunk look stale).
- Under a held mutation lock, a vault whose on-disk name differs only by case
  from the spelling used on the command line is no longer misreported as its
  own portable alias on case-insensitive filesystems (APFS; the lock layer
  never runs on native Windows); the descriptor-pinned vault object is
  recognized as itself. Inspect-time auditing keeps the stricter shipped
  behavior, since an absent init root on a case-insensitive volume cannot
  distinguish itself from an alien sibling.

### Changed

- Vault mutation on hosts without directory-descriptor confinement (native
  Windows) is refused before any side effect with a new
  `UNSUPPORTED_PLATFORM` validation error (exit 2, previously a generic
  `LOCK_FAILED` exit 1 or a traceback), and `init --apply` no longer creates
  an abandoned empty vault directory on refused platforms.
- New transaction write destinations are validated against
  portable-filesystem rules on every platform: Windows-reserved device names
  (`CON`, `NUL`, ...), `:<>|?*"` characters, and trailing dots/spaces are
  rejected with `UNPORTABLE_WRITE_PATH` so an approved plan means the same
  thing everywhere. Reads, retrieval indexing, and journal recovery of
  pre-existing files with such names are intentionally unaffected.
- Degraded-mode path walks now reject Windows directory junctions and mount
  points in addition to symlinks.
- File permission bits feeding plan hashes are normalized to `0o644` on
  Windows, keeping inspect output deterministic.
- Added a `.gitattributes` that disables line-ending translation so checkouts
  hash identically on every platform.
- CI gained a `windows-smoke` job exercising the portable Python surface and
  the new Windows compatibility suite on `windows-latest`.
- Replaced the animated README hero with the selected static PNG cover while
  preserving the warm orbital style.

## [2.0.0] - 2026-07-30

Reliability and evidence refoundation.

### Added

- Standard-library `claude_obsidian` core with fail-closed vault selection,
  recoverable operation transactions, crash recovery, exact changed-path
  manifests, and explicit Git checkpoints.
- Deterministic Obsidian linting, product and capability contracts, portable
  package validation, source and claim ledgers, and additive legacy migration.
- Dry-run-first `init`, `adopt`, methodology configuration, source capture,
  extension setup, and public artifact build and audit commands.
- Offline-first content-addressed capture and durable queues. Image, PDF, and
  EPUB support is metadata-only unless a separately configured adapter is
  explicitly approved.
- Reproducible clean-Git ZIP builder with manifests, checksums, deterministic
  executable modes, and defenses for secrets, private paths, live-vault state,
  symlinks, traversal, collisions, unreviewed binaries, and hostile archives.
- Artifact-only marketplace generation: development source keeps a reviewed
  catalog template under `config/`; release build injects it only into the
  distribution-clean root and verifies that the promoted tree can rebuild.
- Deterministic templates and sample vault, Linux and macOS CI, root-isolation
  tests, concurrency and failure-injection coverage, and automatic test
  discovery.
- Adversarial regression coverage for symlink and parent-swap escapes, stale
  approvals, signed credential URLs, provenance violations, staged Git state,
  checkpoint interruption, and transaction finalization windows.

### Changed

- Rebuilt the README around the product promise, compounding loop, real vault
  examples, concise onboarding, trust architecture, and honest capability
  boundaries.
- Adopted the warm orbital cover system, added the selected metadata-stripped
  static PNG cover, preserved the Obsidian screenshots, and aligned the
  self-contained SVG architecture diagrams to the new style.
- All 15 skills now use canonical two-field Agent Skills frontmatter and one
  host-neutral operation contract.
- Parallel ingestion and research workers are draft-only. One orchestrator
  inspects and applies the complete knowledge operation.
- Query and lint are read-only. Persistence and repairs are separate reviewed
  operations.
- Claude hooks are bounded SessionStart and Stop adapters. Stop reports recovery
  state; SessionStart context injection requires the explicit
  `CLAUDE_OBSIDIAN_SESSION_CONTEXT=1` opt-in. Neither mutates knowledge or Git.
- Setup and installation helpers default to previews, use selected user vaults,
  avoid plugin-cache state, and preserve existing configuration.
- Portable installation creates directly discoverable per-skill links at each
  host's current skill root, and executable skills resolve product helpers by
  absolute installed paths rather than the user-vault working directory.
- Retrieval now removes stale chunks, invalidates derived indexes, deduplicates
  before top-K, confines paths, uses task-specific Nomic prefixes, and restores
  the complete BM25 result when reranking cannot be trusted. Query size and
  result counts are bounded; invalid limits and oversized queries fail with
  nonzero, actionable usage errors.
- CJK retrieval now normalizes Unicode input and indexes bounded character
  n-grams so Japanese, Chinese, Korean, Bopomofo, and mixed-width queries can
  overlap longer documents; legacy derived indexes fail closed with rebuild
  guidance.
- Optional semantic reranking defaults to the multilingual Nomic v2 MoE model,
  uses Ollama's current single-input embed API, supports explicit model
  selection with exact tag semantics, and retains deterministic BM25 order when
  the selected local model is unavailable.
- Public release scanning rejects recognizable personal email addresses while
  retaining only reserved example domains and GitHub-generated noreply
  identities for fixtures and provenance; SSH clone locators and numeric
  package-version specifiers are not misclassified as email addresses.
- Product source, user vaults, deterministic templates, and public artifacts
  are explicit separate roles.
- Distributable setup references now follow the same transaction, privacy,
  plugin-review, TLS, and evidence boundaries as the skills.
- Dry-run/apply workflows are bound to exact canonical, vault-specific plan
  hashes. Transaction targets use no-follow vault-relative writes and unlinks,
  reserve product/runtime namespaces, and enforce declared workflow scopes;
  provenance contracts are enforced during inspect, apply, lint, and checkpoint.
- Explicit checkpoints now construct and verify Git objects through a temporary
  index, update refs by compare-and-swap, and recover from a durable pending
  record without consuming unrelated staged or intent-to-add state. Content and
  executable modes must both match the transaction result.
- Capability readiness now distinguishes configured workflows from genuine
  behavioral verification; schema/self-checks cannot promote a capability.
- Provenance identities now collapse RFC-equivalent IPv6, IDN, Unicode/IRI,
  default-port, dot-segment, and percent-encoding URL spellings before source
  independence is counted; malformed/non-scalar forms fail closed.
- Zettelkasten routing now combines its UTC microsecond prefix with a UUIDv4
  nonce, preventing rapid or concurrent preview collisions without allocator
  writes. Legacy format metadata is normalized through reviewed mode changes,
  overlong UTF-8 components are hash-suffixed within the 255-byte portability
  floor, and existing timestamp-only filenames remain valid.

### Removed

- Duplicate command mirrors and generic PostToolUse or PostCompact behavior.
- Direct shared writes, automatic Git commits, and per-file locks from the
  supported mutation path.
- Unsupported comparative, performance, and capability claims from current
  product documentation.
- Root contributor-vault Obsidian snippets from the public artifact; the
  project-owned deterministic template snippet remains.

### Compatibility

- Existing vaults remain readable. Migration is additive, idempotent, and
  preserves the legacy raw manifest byte-for-byte.
- `scripts/wiki-lock.sh` remains a deprecated v1 compatibility helper only.
- Product tools never publish, push, tag, or mutate public collaboration state
  without owner approval.

## [1.9.2] - 2026-05-27

- Added bounded local prompt-cache statistics to explicitly approved
  contextual-prefix API calls.
- Hardened explicit path handling and expanded hermetic contextual-prefix tests.

## [1.9.1] - 2026-05-18

- Hardened legacy lock path confinement, transport probes, cache warnings, and
  remote Ollama consent.
- Added operator-facing single-tenant threat-model documentation.

## [1.9.0] - 2026-05-18

- Added the 10-stage OBSERVE, OBSERVE, LISTEN, THINK, CONNECT, CONNECT, FEEL,
  ACCEPT, CREATE, GROW reasoning skill.
- Added repository contribution, security, issue, pull-request, and CI
  foundations.

## [1.8.2] - 2026-05-18

- Preserved manual transport overrides and hardened mode routing, input
  sanitization, and local vault selection.
- Expanded verifier and retrieval tests.

## [1.8.0] - 2026-05-17

- Added optional Generic, LYT, PARA, and Zettelkasten methodology modes.
- Added deterministic path routing and non-destructive mode configuration.

## [1.7.2] - 2026-05-17

- Added Unicode-aware BM25 tokenization and retrieval failure hardening.
- Improved cache locking, progress reporting, and invalid-input diagnostics.

## [1.7.1] - 2026-05-17

- Made contextual-prefix egress explicit and added a read-only verifier role.
- Hardened transport JSON handling and legacy retrieval failure recovery.

## [1.7.0] - 2026-05-17

- Added optional contextual retrieval, BM25, local reranking, transport
  detection, and a legacy multi-writer compatibility layer.
- Added the `wiki-cli` and `wiki-retrieve` skills.

## [1.6.0] - 2026-04-24

- Added opt-in boundary-first autoresearch and its deterministic graph scorer.

## [1.5.1] - 2026-04-24

- Hardened vault path confinement and aligned DragonScale rollout metadata.

## [1.5.0] - 2026-04-24

- Added opt-in fold, deterministic-address, and semantic-tiling prototypes.
- Added the initial test harness and extension setup helpers.

## [1.4.3] - prior

- Earlier project history remains available in Git.
