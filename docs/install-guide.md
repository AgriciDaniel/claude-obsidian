# Install claude-obsidian

claude-obsidian has two independent parts:

1. the product package (skills, portable core, Claude adapter, and templates);
2. a user-owned Obsidian vault containing mutable knowledge.

Do not use an installed plugin cache as the vault. A source clone is suitable
for development, but a normal user vault should be a separate directory.

## Requirements

- Python 3.11 or newer
- an Agent Skills compatible host, or Claude Code 2.1.336 or newer for the
  plugin. A hook of the plugin asks you before a paid, remote or deleting action,
  and Claude Code repaired such hooks step by step
  ([changelog](https://code.claude.com/docs/en/changelog), read 2026-12-23): until
  2.1.211 auto mode could skip the question for some commands, until 2.1.314 the
  Monitor tool started commands without the hook, until 2.1.321 another hook could
  make the question disappear, until 2.1.326 the one-time ticket could get lost when
  several hooks answered, until 2.1.327 VS Code did not show the plan and the cost,
  and until 2.1.336 `/reload-plugins` could drop the hooks of a plugin. Without the
  question and the ticket the script itself still refuses to run
- Obsidian when you want its visual editor
- Bash for installer and optional legacy-extension scripts
- Git only for source development, release builds, or explicit checkpoints
- On Windows: WSL for vault writes; native Windows supports read-only
  inspection and dry-runs, see the [Windows and WSL guide](windows-wsl.md)

## Claude Code marketplace

Add the public catalog and install the namespaced plugin:

```bash
claude plugin marketplace add AgriciDaniel/claude-obsidian
claude plugin install claude-obsidian@agricidaniel-claude-obsidian
claude plugin list
```

[One command](https://code.claude.com/docs/en/plugins/publish)
adds the catalog and installs the plugin:

```bash
claude plugin install claude-obsidian --marketplace AgriciDaniel/claude-obsidian
```

Upgrading from 2.x or 3.0.0? See [Upgrade and rollback](#upgrade-and-rollback).

A private development tree that holds contributor-vault state has no
`.claude-plugin/marketplace.json`; it can contain contributor-vault state and
must not be added as a marketplace. The deterministic release builder injects
that manifest only into its audited output. The public default branch must be
promoted from the extracted audited artifact before these marketplace commands
are advertised for a new version.

Invoke skills as `/claude-obsidian:wiki`,
`/claude-obsidian:wiki-ingest`, and `/claude-obsidian:save`.

The plugin cache contains read-only product assets. Run Claude from the user
vault, set `CLAUDE_OBSIDIAN_VAULT`, or pass `--vault` to portable commands.

## Local Claude plugin development

From a product clone:

```bash
claude --plugin-dir <product-repository>
```

This mode is for testing uninstalled changes. Skills remain namespaced. It does
not convert the product repository into a user vault.

## Portable Agent Skills hosts

Most hosts read one shared folder, `~/.agents/skills/`. The installer links the
skills there once. It shows a preview until you add `--apply`:

```bash
bash scripts/setup-multi-agent.sh
bash scripts/setup-multi-agent.sh --apply
```

Each skill is a link `~/.agents/skills/<name>` to `<product-repository>/skills/<name>`.
You can also make these links by hand. A link is created only when nothing is
there; an existing skill or link is never replaced. Check readiness without
writing:

```bash
bash scripts/setup-multi-agent.sh --check
```

Where each host looks for skills in your home folder, from its own documentation,
opened on 2026-12-22 (Codex, ZCode and Grok Build again on 2026-12-23):

| Host | Folder | `--host` value | Source |
|---|---|---|---|
| Antigravity app and CLI | `~/.agents/skills/` | `antigravity` | [Skills](https://antigravity.google/docs/skills) |
| Antigravity IDE (standalone) | `~/.gemini/config/skills/` | `antigravity-ide` | [Skills](https://antigravity.google/docs/skills) |
| Codex | `~/.agents/skills/` | `codex` | [Build skills](https://learn.chatgpt.com/docs/build-skills) |
| Devin Desktop (was Windsurf) | `~/.agents/skills/` | `devin` | [Customizations](https://docs.devin.ai/desktop/devin-local/customizations) |
| Gemini CLI | `~/.agents/skills/` | `gemini` | [Skills](https://geminicli.com/docs/cli/skills/) |
| GitHub Copilot | `~/.agents/skills/` | `copilot` | [Agent skills](https://docs.github.com/en/copilot/concepts/customizations/agent-skills) |
| Grok Build (was Cursor) | `~/.agents/skills/` | `grok-build` | [Agent skills](https://docs.grok.com/build/agents-window/skills) |
| OpenCode | `~/.agents/skills/` | `opencode` | [Skills](https://opencode.ai/docs/skills/) |
| ZCode | `~/.zcode/skills/` | `zcode` | [Skills](https://zcode.z.ai/en/docs/skill) |

These hosts are not tested by us. The Antigravity IDE needs its own `--host` value.
The page of ZCode says that it "also supports the .agents/skills folder", without
saying at which level, so add its own folder only when it does not show the skills:

```bash
bash scripts/setup-multi-agent.sh --host zcode --apply
```

`--host all` covers every folder in the table.

**Codex.** Since Codex CLI 0.176.0 the model sees only names and folders of skills at
the start, not their descriptions, so it may not pick one by itself. Name the skill
(`$wiki-ingest`), or set `omit_skill_descriptions = false` under `[features]` in
`~/.codex/config.toml` and restart Codex
([Build skills](https://learn.chatgpt.com/docs/build-skills)).

**Grok Build.** Its terminal app "automatically reads Claude Code marketplaces,
plugins, skills, MCPs, agents, hooks". When you use both, it may already have this
plugin, hooks included, so look there before you link the skills
([compatibility](https://docs.grok.com/build/features/skills-plugins-marketplaces)).

**Google plans.** Since 2026-06-18 free, AI Pro and AI Ultra accounts use
Antigravity. Gemini CLI remains for Gemini Code Assist Standard and Enterprise
licenses and for paid API keys, see its
[README](https://github.com/google-gemini/gemini-cli/blob/main/README.md).

**New names.** [Windsurf is now Devin Desktop](https://docs.devin.ai/desktop/devin-desktop-faq)
and [Cursor is now Grok Build](https://grok.com/news/cursor-is-now-grok-build).
The old values `--host windsurf` and `--host cursor` keep working.

### For one project only

The shared folder already covers all your projects. To link the skills in a
single project instead, name it:

```bash
bash scripts/setup-multi-agent.sh --host antigravity --workspace <workspace> --apply
```

With `--workspace`, `antigravity`, `copilot`, `devin` and `grok-build` use
`<workspace>/.agents/skills/`. `cursor` and `windsurf` use the folders of earlier
versions, `<workspace>/.cursor/skills/` and `<workspace>/.windsurf/skills/`, which
Grok Build and Devin Desktop still read. The Grok Build terminal app scans
`.cursor/` by default (`GROK_CURSOR_SKILLS_ENABLED`,
[settings](https://docs.grok.com/build/settings/reference)). Its page names the shared
folder `~/.agents/skills/`, so that is the safe choice for it.

## Create a new vault

Review the initialization plan first:

```bash
python3 scripts/claude-obsidian.py init <new-vault> \
  --generated-at <ISO-UTC> --operation-id init-reviewed
```

Apply the same operation only after the destination and changed paths look
correct:

```bash
python3 scripts/claude-obsidian.py init <new-vault> \
  --generated-at <ISO-UTC> --operation-id init-reviewed \
  --approved-plan-sha256 <reviewed-sha256> --apply
```

The generated vault contains:

- `.gitignore`, privacy-safe defaults excluding `.vault-meta/` runtime state,
  Obsidian workspace state, and live `.mcp.json` launch configuration;
- `.claude-obsidian.json`, workspace identity and vault selection;
- `inbox/`, visible source intake;
- `.raw/`, immutable source payloads and legacy delta manifest;
- `wiki/`, index, log, hot cache, overview, and generated notes;
- `.obsidian/`, minimal non-destructive Obsidian defaults;
- `.vault-meta/`, ignored runtime state created when needed.

Initialization does not add an upstream Git remote or install community
plugins. Open the new directory through Obsidian's vault picker.

## Adopt an existing vault

Adoption scans an existing Obsidian directory and proposes only missing product
metadata and foundation files:

```bash
python3 scripts/claude-obsidian.py adopt <existing-vault> \
  --generated-at <ISO-UTC> --operation-id adopt-reviewed
python3 scripts/claude-obsidian.py adopt <existing-vault> \
  --generated-at <ISO-UTC> --operation-id adopt-reviewed \
  --approved-plan-sha256 <reviewed-sha256> --apply
```

It preserves existing notes and Obsidian JSON. `--force` is intentionally
separate and should be used only after inspecting replacement targets.

For older claude-obsidian layouts, add provenance ledgers and workspace config
with an additive migration:

```bash
python3 scripts/claude-obsidian.py migrate --vault <existing-vault> \
  --generated-at <ISO-UTC> --operation-id migrate-reviewed
python3 scripts/claude-obsidian.py migrate --vault <existing-vault> \
  --generated-at <ISO-UTC> --operation-id migrate-reviewed \
  --approved-plan-sha256 <reviewed-sha256> --apply
```

Migration is idempotent, does not infer claims from prose, and leaves the
legacy `.raw/.manifest.json` byte-for-byte unchanged.

## Vault selection

Mutable commands use this precedence:

1. `--vault <path>`
2. `CLAUDE_OBSIDIAN_VAULT`
3. nearest `.claude-obsidian.json` (only a vault inside that file's own folder)
4. nearest unambiguous initialized vault from the current directory

If selection fails, the command exits without mutation. The product/plugin root
is rejected as an implicit vault.

Verify a selected vault:

```bash
python3 scripts/claude-obsidian.py doctor --vault <vault>
python3 scripts/claude-obsidian.py contracts --vault <vault>
```

`contracts --verify` also runs the plugin's own test files for each capability,
which can take a minute. Add `--capability NAME` to check only one.

Doctor checks metadata directory safety and write/search permissions without
creating files. A missing `.vault-meta` is ready only when the vault directory
permits its creation. Readiness is a point-in-time diagnostic; transactions
still recheck paths, conflicts and permissions before applying changes.

## Optional configuration

The portable filesystem transport always remains available. Detect an active,
supported Obsidian CLI without persisting a snapshot:

```bash
bash scripts/detect-transport.sh --peek --vault <vault>
```

Optional extensions are explicit and vault-scoped:

```bash
bash scripts/setup-mode.sh --vault <vault>
bash scripts/setup-retrieve.sh --vault <vault>
bash scripts/setup-dragonscale.sh --vault <vault>
```

Read each script's preview before applying. Retrieval may use local BM25 alone;
model-based contextual prefixes or remote endpoints require explicit egress
consent. Optional tools such as Ollama and defuddle are capability-detected.
DragonScale is an optional extra for large vaults; its
[guide](dragonscale-guide.md) says what each part does.

Using the vault on more than one computer? Use one writer machine at a time and
read [using a vault on several devices](multiple-devices.md) first.

## First operation

Place a source in `inbox/`. Inspect the byte-capture plan:

```bash
python3 scripts/claude-obsidian.py capture plan --vault <vault>
```

Create immutable content-addressed copies only when the plan is correct:

```bash
python3 scripts/claude-obsidian.py capture apply --vault <vault> \
  --generated-at <ISO-UTC> --operation-id capture-reviewed
python3 scripts/claude-obsidian.py capture apply --vault <vault> \
  --generated-at <ISO-UTC> --operation-id capture-reviewed \
  --approved-plan-sha256 <reviewed-sha256> --apply
```

Then invoke the host's `wiki-ingest` skill. Image, PDF, and EPUB semantic
extraction is not built into the core; those formats currently receive bounded
metadata unless a separately configured adapter is explicitly approved.

## Upgrade and rollback

The Claude plugin is `claude-obsidian`, and its commands are
`/claude-obsidian:*`. From 2.x, update it as usual:

```bash
claude plugin marketplace update agricidaniel-claude-obsidian
claude plugin update claude-obsidian@agricidaniel-claude-obsidian
```

Version 3.0.0 alone was named `agricidaniel-obsidian`. If you installed it,
the marketplace `renames` map moves you back, then you install once:

```bash
claude plugin marketplace update agricidaniel-claude-obsidian
claude plugin install claude-obsidian@agricidaniel-claude-obsidian
```

Restart Claude Code after either path. Managed settings that name
`agricidaniel-obsidian` need an administrator change. See the
[namespace migration](namespace-migration.md) for verification and rollback.

For other hosts, pull the updated product clone and refresh the links:

```bash
git pull
bash scripts/setup-multi-agent.sh --check
bash scripts/setup-multi-agent.sh --apply
```

Pass the same `--host` and `--workspace` flags you used during installation.
Existing links see updated skill text right after `git pull`; `--apply` only adds
links for new skills.

Earlier versions linked the skills a second time for OpenCode
(`~/.config/opencode/skills/`), Antigravity (`~/.gemini/config/skills/`) and
Gemini CLI (`~/.gemini/skills/`). These links still work, but a host that reads
both folders uses only one copy of each skill, and that can be the old one. OpenCode
takes the source registered later, Antigravity prefers `~/.gemini/config/skills/`, and
Gemini CLI prefers `~/.agents/skills/`. The installer reports such a folder as
`OLD LINKS` and prints the command that cleans it, for example:

```bash
bash scripts/setup-multi-agent.sh --uninstall --from ~/.config/opencode/skills
bash scripts/setup-multi-agent.sh --uninstall --from ~/.config/opencode/skills --apply
```

It never deletes them on its own. Keep the links in `~/.gemini/config/skills/` if
you use the standalone Antigravity IDE.

Upgrade product code independently from the user vault. Before a migration or
large ingest, make a normal backup or snapshot. Knowledge writes are journaled;
run recovery after an interrupted operation:

```bash
python3 scripts/claude-obsidian.py transaction recover --vault <vault>
```

Recovery conservatively preserves stale or foreign lock identities. Only after
confirming no writer is active may an operator add `--force-stale-lock`.

Git history is optional and never automatic. To checkpoint a completed
transaction (list several ids when they changed the same files):

```bash
python3 scripts/claude-obsidian.py checkpoint <operation-id> --vault <vault> \
  --as-of YYYY-MM-DD
```

Checkpointing uses a temporary index, verifies exact Git blob bytes, refuses
pre-existing staged state, and resumes an interrupted ref/index finalization
from its vault-local pending record.

## Uninstall

Remove the host integration, not the vault:

```bash
claude plugin uninstall claude-obsidian@agricidaniel-claude-obsidian
claude plugin marketplace remove agricidaniel-claude-obsidian
```

For portable hosts, preview the removal of the skill links, then apply it. Do
this before you delete the product clone:

```bash
bash scripts/setup-multi-agent.sh --uninstall
bash scripts/setup-multi-agent.sh --uninstall --apply
```

This looks in every folder in your home folder that this or an earlier version
used, and removes only links that lead to a skill of this clone. Real folders,
links to anything else and the emptied folders stay. Add `--workspace <folder>`
to look in a project too, or use `--from <folder>` to clean one folder only. To
go back, run the installer again.

User notes, sources, ledgers, and Obsidian settings remain untouched. The small
folder `~/.local/state/skill-approvals` holds approval plans of this and other
plugins by the same author; it is safe to delete when none of them is in use.

## Troubleshooting

| Symptom | Check |
|---|---|
| Install or update says that the plugin `needs Claude Code >=2.1.336, this is` an older version | Run `claude update`, restart Claude Code and repeat the command; until then a new install is refused and an update keeps the version you have. Only Claude Code 2.1.323 and later check this: 2.1.76 to 2.1.322 install the plugin without a word, so compare `claude --version` yourself, and 2.0.15 to 2.1.75 cannot load it and report `Unrecognized key` ([manifest reference](https://code.claude.com/docs/en/plugins/manifest-reference#fields), read 2026-12-23). A plugin read from a local folder loads anyway, with a note. |
| Skill is not discovered | Confirm `<host-skill-root>/<name>/SKILL.md` resolves to the matching product skill; rerun installer `--check`. |
| Command says no vault selected | Run from the vault, pass `--vault`, or set `CLAUDE_OBSIDIAN_VAULT`. If you have no vault yet, use the `wiki` skill to create one. |
| `VAULT_OUTSIDE_WORKSPACE` | A project config points to a vault outside its own folder. If you mean that vault, repeat the command with `--vault <path>`, or set `CLAUDE_OBSIDIAN_VAULT` to use it from every project. |
| Plugin-root refusal | Select a separate user vault; plugin cache writes are unsupported. |
| Transaction conflict / exit 75 | Another operation is active or a target changed; reread, rebuild, and inspect a new bundle. |
| Obsidian CLI is unavailable | Use filesystem reads; start Obsidian, or update it to 1.15.1 or newer, before retrying CLI transport. |
| Capture adapter is not implemented | Inspect `capture adapters`; configure a separate runner only with explicit consent. |
| Writes refused with `UNSUPPORTED_PLATFORM` on Windows | Vault mutation requires WSL; see the [Windows and WSL guide](windows-wsl.md). |
| WSL installed but `wsl --status` hangs | Follow Microsoft's diagnostic and reporting flow in the [Windows and WSL guide](windows-wsl.md#wsl-troubleshooting); do not assume a cause without evidence. |
| Native dry-run approval fails in WSL with `PLAN_CHANGED` | Approval hashes bind the reviewing environment; redo the dry-run inside WSL ([details](windows-wsl.md#wsl-troubleshooting)). |

Run `make test` in the product repository when developing or packaging changes.
