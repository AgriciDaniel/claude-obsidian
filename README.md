<!--
  claude-obsidian: a free, open-source AI second brain for Obsidian and Claude Code, by Agrici Daniel.
  Drop in sources and Claude reads, links and files them into a connected knowledge graph of plain Markdown you own.
  Personal knowledge management (PKM), AI note-taking and a local-first wiki, based on Andrej Karpathy's LLM Wiki pattern.
  Skills and read-only agents. For Claude Code, Codex, OpenCode, Antigravity, Gemini CLI, GitHub Copilot, ZCode, Grok Build (was Cursor) and Devin Desktop (was Windsurf). MIT licensed.
-->

<img src="assets/readme/hero.svg" width="1200" height="420" alt="claude-obsidian, an AI second brain for Obsidian: files from inbox/, a pasted note and approved web research become linked notes in one safe transaction, a constellation of knowledge grows, and an answer is saved as a new note." />

<h1 align="center">claude-obsidian</h1>

<p align="center">
  <b>Your AI second brain for <a href="https://obsidian.md">Obsidian</a>, built for <a href="https://claude.com/product/claude-code">Claude Code</a>.</b><br />
  Drop in sources. Get a connected wiki that grows every time you use it.
</p>

<p align="center">
  <a href="#install">Install</a> ·
  <a href="#see-the-vault">See the vault</a> ·
  <a href="#many-skills-one-system">Skills</a> ·
  <a href="#meet-the-crew">Agents</a> ·
  <a href="#nothing-gets-lost">Safety</a> ·
  <a href="#what-it-runs-and-what-it-reaches">What it runs</a> ·
  <a href="#shape-the-vault-to-the-way-you-think">Modes</a> ·
  <a href="#faq">FAQ</a>
</p>

<p align="center">
  <a href="https://github.com/AgriciDaniel/claude-obsidian/actions/workflows/test.yml"><img src="https://github.com/AgriciDaniel/claude-obsidian/actions/workflows/test.yml/badge.svg" alt="Tests" /></a>
  <a href="https://code.claude.com/docs/en/plugins/overview"><img src="https://img.shields.io/badge/Claude%20Code-plugin-7c3aed" alt="Claude Code plugin" /></a>
  <a href="https://agentskills.io"><img src="https://img.shields.io/badge/Agent%20Skills-compatible-2563eb" alt="Agent Skills compatible" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License: MIT" /></a>
  <a href="CHANGELOG.md"><img src="https://img.shields.io/badge/release-v4.0.0-d97745" alt="Release v4.0.0" /></a>
  <a href="https://github.com/AgriciDaniel/claude-obsidian/stargazers"><img src="https://img.shields.io/github/stars/AgriciDaniel/claude-obsidian?style=flat" alt="GitHub stars" /></a>
  <a href="https://www.skool.com/ai-marketing-hub-pro"><img src="https://img.shields.io/badge/AI%20Marketing%20Hub-Pro%20community-purple" alt="AI Marketing Hub Pro community" /></a>
</p>

<p align="center">
  <a href="https://www.star-history.com/agricidaniel/claude-obsidian">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/badge?repo=AgriciDaniel/claude-obsidian&type=trending&theme=dark" />
      <img src="https://api.star-history.com/badge?repo=AgriciDaniel/claude-obsidian&type=trending" alt="GitHub Trending Repository of the Day" />
    </picture>
  </a>
</p>

**claude-obsidian turns the things you read into a knowledge base that keeps getting more useful.** Drop a paper, an article, a transcript or your own notes into the vault, and Claude reads them, writes linked notes with sources, and files everything into one connected knowledge graph you can explore in Obsidian.

- **Capture.** Put sources in `inbox/`. The originals are kept, untouched, so every summary can point back to where it came from.
- **Connect.** Claude writes linked pages, indexes and maps of content, so new ideas join the graph instead of piling up.
- **Ask.** Get answers from what your vault already knows, with citations, without changing a single file.
- **Save.** Keep the answers worth keeping as notes, one at a time, when you ask.
- **Check.** A health check finds dead links, orphan pages and gaps before they spread.

Everything stays as plain Markdown files on your computer. No cloud database, no lock-in, no telemetry. Apart from the AI tool you chat with, nothing leaves your machine unless you say so.

## See the vault

The result is a normal Obsidian vault that stays useful with or without an AI: browse it in Graph view, or lay it out as a map in Obsidian Canvas.

<p align="center">
  <img src="assets/screenshots/graph-view.png" alt="A claude-obsidian vault in Obsidian Graph view: linked notes grouped into clusters" width="49%" />
  <img src="assets/screenshots/wiki-map-view.png" alt="A claude-obsidian knowledge map in Obsidian Canvas, with hub pages, indexes and linked ideas" width="49%" />
</p>

<p align="center"><sub>Linked notes in Graph view · A knowledge map in Obsidian Canvas</sub></p>

## Install

<img src="assets/readme/install.svg" width="1200" height="420" alt="Installing claude-obsidian: a terminal adds the marketplace and installs the plugin, an inventory fills with the skills and the agents march in. /claude-obsidian:wiki previews the new vault first and creates it only after you approve. PRESS START." />

You need [Claude Code](https://claude.com/product/claude-code) 2.1.336 or newer, Python 3.11 or newer and, for the visual side, [Obsidian](https://obsidian.md). Install the plugin with two commands:

```bash
claude plugin marketplace add AgriciDaniel/claude-obsidian
claude plugin install claude-obsidian@agricidaniel-claude-obsidian
```

Or do both at once:

```bash
claude plugin install claude-obsidian --marketplace AgriciDaniel/claude-obsidian
```

Then open the folder you want as your vault and start Claude Code there:

```bash
claude                                   # start Claude Code in your vault folder

/claude-obsidian:wiki                    # set up the vault (shows you a preview first)
/claude-obsidian:wiki-ingest             # turn what is in inbox/ into linked notes
/claude-obsidian:wiki-query              # ask a question, answered from your notes
/claude-obsidian:save                    # keep a good answer as a note
/claude-obsidian:wiki-lint               # health check: dead links, orphans, gaps
```

Open the same folder in Obsidian with **Open folder as vault** to browse your notes as they grow.

Already have an Obsidian vault? `/claude-obsidian:wiki` can adopt it without moving your notes. The [installation guide](docs/install-guide.md#adopt-an-existing-vault) walks through it.

<details>
<summary><b>Other AI tools: Codex, OpenCode, Antigravity, Gemini CLI, GitHub Copilot, Grok Build (was Cursor), Devin Desktop (was Windsurf) and ZCode</b></summary>
<br />

claude-obsidian is a set of [Agent Skills](https://agentskills.io), so it also runs in other hosts. From a copy of this repo, preview the setup, then apply it:

```bash
git clone https://github.com/AgriciDaniel/claude-obsidian.git
cd claude-obsidian
bash scripts/setup-multi-agent.sh            # preview, writes nothing
bash scripts/setup-multi-agent.sh --apply    # link the skills
```

This links the skills once, in `~/.agents/skills/`. All the tools above read that folder, except the standalone Antigravity IDE (`--host antigravity-ide`). ZCode names it too, next to its own folder: if it does not show the skills, use `--host zcode`.

Codex CLI 0.176.0 and newer shows the model only the names of skills, not what they are for. Type `$wiki-ingest`, `$wiki-query` and so on, or set `omit_skill_descriptions = false` under `[features]` in `~/.codex/config.toml` and restart Codex.

Using a Google plan? Choose Antigravity. Gemini CLI is now for enterprise licenses and paid API keys.

To take the links out again, run `bash scripts/setup-multi-agent.sh --uninstall`. It shows a preview first and removes only links that lead to this copy of the repo. Single projects and every host are covered in the [installation guide](docs/install-guide.md#portable-agent-skills-hosts).

</details>

<details>
<summary><b>Windows</b></summary>
<br />

On Windows, use WSL for anything that writes to the vault. Native Windows can inspect and preview, and stops with a clear error instead of writing. The [Windows and WSL guide](docs/windows-wsl.md) has the details.

</details>

<details>
<summary><b>Upgrading from 2.x, 3.0.0, or non-Claude hosts</b></summary>
<br />

Claude Code:

```bash
claude plugin marketplace update agricidaniel-claude-obsidian
claude plugin update claude-obsidian@agricidaniel-claude-obsidian
```

Version 3.0.0 alone used the plugin name `agricidaniel-obsidian`. If you installed that one, run the marketplace update, then `claude plugin install claude-obsidian@agricidaniel-claude-obsidian`, and restart Claude Code. See the [namespace migration](docs/namespace-migration.md).

Other AI tools:

```bash
git pull
bash scripts/setup-multi-agent.sh --check
bash scripts/setup-multi-agent.sh --apply
```

Pass the same `--host` and `--workspace` flags used during install.

Earlier versions made a second set of links for OpenCode, Antigravity and Gemini CLI. The script reports them and prints the command that removes them. It never deletes them on its own.

</details>

## Many skills, one system

<img src="assets/readme/skills.svg" width="1200" height="420" alt="The claude-obsidian skills as planets orbiting the vault crystal: core workflows, extensions and reference skills. The crew visits each one by saucer while the skill log fills up." />

Talk to it in plain words, or call any skill by name with `/claude-obsidian:<skill>`. Open a group to see what is inside.

<details open>
<summary><b>Build and use the wiki</b></summary>
<br />

| Skill | What it does |
|---|---|
| `wiki` | Sets up a new vault or adopts yours, checks it is ready and routes your request |
| `wiki-ingest` | Turns captured sources into linked pages with their sources recorded |
| `wiki-query` | Answers from what is already in the vault, read-only |
| `save` | Keeps one answer or insight as a note, only when you ask |
| `wiki-lint` | Finds dead links, orphan pages, missing metadata and empty sections |

</details>

<details>
<summary><b>Extend the workflow</b></summary>
<br />

| Skill | What it does |
|---|---|
| `autoresearch` | Bounded web research, only with your consent, merged after review |
| `canvas` | Creates and updates Obsidian Canvas boards |
| `defuddle` | Plans a clean Markdown capture of a web page; the cleaner itself is an optional external tool |
| `wiki-fold` | Rolls up the operation log into short, traceable summaries |
| `wiki-mode` | Sets how new notes are filed: Generic, LYT, PARA or Zettelkasten |
| `wiki-retrieve` | Local BM25 search with optional reranking |
| `wiki-cli` | Reads and searches through the official Obsidian command line |

</details>

<details>
<summary><b>Reference</b></summary>
<br />

| Skill | What it does |
|---|---|
| `obsidian-markdown` | Correct Obsidian Markdown: links, embeds, callouts and properties |
| `obsidian-bases` | Native .base tables, cards, filters and formulas |
| `think` | A structured review loop for hard decisions |

</details>

## Meet the crew

<img src="assets/readme/crew.svg" width="1200" height="420" alt="Meet the crew: read-only agents on a turntable. wiki-ingest reads one source and drafts pages, wiki-lint reviews the linter result and returns a health report, and the verifier checks a proposed change. Only the transaction core writes to the vault." />

Behind the skills, agents do the heavy reading and checking. All of them are **read-only**: none can run a command or change a file. They hand back drafts and reports, and only one place, the transaction core, ever writes your notes.

| Agent | What it does |
|---|---|
| `wiki-ingest` | Reads one captured source and hands back page drafts, with the hash it expects each target to have |
| `source-reader` | Reads web pages you approved for research and hands back quotes and claims. It has web tools only, so it cannot open your vault |
| `wiki-lint` | Reviews the linter result it is given, double checks surprising findings, and returns a health report |
| `verifier` | Reads a proposed change and its test results, and ranks what it finds |

**Built for:**

- **Researchers and students** who read a lot and want every note to point back to its source.
- **Writers and creators** who want ideas from videos, articles and books to connect instead of getting lost in folders.
- **Builders and teams** who keep project knowledge in Markdown and want an AI that can search it, cite it and keep it tidy.

## Nothing gets lost

<img src="assets/readme/safety.svg" width="1200" height="420" alt="Nothing gets lost: Claude records a hash of each note, plans one change and applies it as one transaction. When the power cuts out mid write, the journal rewinds the vault. When you edit a note during planning, a conflict stops the write instead of overwriting your edit." />

Your notes matter, so every change to the vault works like a careful save:

1. **Read first.** Claude reads every note it will touch and records a fingerprint (a SHA-256 hash) of each one.
2. **One plan, one apply.** Helpers can work in parallel, but they only hand back drafts. Claude merges them into one plan, checks it, and applies it as a single transaction.
3. **Undo if anything breaks.** A journal keeps backups during the write. If the power cuts out halfway, `transaction recover` rolls the unfinished change back from the journal.
4. **Your edits win.** If you change a note in Obsidian while Claude is planning, the fingerprint no longer matches and the write stops with a conflict instead of overwriting you.

Web research, Git checkpoints and anything that sends data off your machine are separate steps that ask you first.

<details>
<summary><b>For the curious: how the vault is chosen and protected</b></summary>
<br />

The plugin never treats its own folder or cache as your vault. A vault is picked explicitly: through `CLAUDE_OBSIDIAN_VAULT`, the nearest `.claude-obsidian.json`, or one clear initialized parent folder. If it is not sure, it exits without writing.

The lock coordinates local writers that cooperate with it. Other devices and external editors do not share it, so keep backups, especially when you sync Canvas or Base files. Read the [transaction contract](skills/wiki/references/operation-transactions.md), the [provenance contract](skills/wiki/references/provenance.md) and the [Compound Vault guide](docs/compound-vault-guide.md) for the full detail.

</details>

## What it runs and what it reaches

The plugin has no server, no background process and no telemetry. This is everything it runs and contacts on its own:

| | What | When |
|---|---|---|
| **Hook** `SessionStart` | Tells you when an earlier write was interrupted. Can also load your recent context | The warning: only inside a vault. The context: only if you set `CLAUDE_OBSIDIAN_SESSION_CONTEXT=1` |
| **Hook** `Stop` | Tells you when a write needs recovery | Only when there is something to say |
| **Hook** `PreToolUse` | Shows you the question before a paid, remote or deleting action of this plugin | Reads only shell commands that name `approval_gate`, `skill-approvals`, `--plan` or `APPROVAL_TICKET=`, and the path of each file write, to keep writes out of the approval folder. It asks only about this plugin's plans |
| **Host** `api.anthropic.com` | Writes short context lines that improve search. **Costs money** | Only with `--allow-egress`, your own `ANTHROPIC_API_KEY`, and your yes to a plan that names the highest cost |
| **Host** your Ollama server | The same context lines, reranking and duplicate checks, free | Only when you turn it on. A server on another machine needs its own flag |

Claude itself, the web tools of your AI tool, and extras you install, such as Defuddle, make their own connections. [hooks/README.md](hooks/README.md) describes the hooks, and [PRIVACY.md](PRIVACY.md) what stays on your machine.

**The rules are in code, not only in the instructions to the AI:**

| Rule | Enforced by |
|---|---|
| **Spend.** No paid request without your yes | `scripts/approval_gate.py`, called by `scripts/contextual-prefix.py` |
| **Send.** Text from your notes goes to an Ollama server on another machine only after your yes | `scripts/approval_gate.py`, called by `scripts/contextual-prefix.py`, `scripts/tiling-check.py` and `scripts/rerank.py` |
| **Delete.** Deleting old history or forcing the vault's write lock open needs your yes. Changes to notes can create and replace, never delete | `scripts/approval_gate.py` and `claude_obsidian/transaction.py` |
| **Publish.** Nothing here pushes or publishes. A Git checkpoint is a local commit you ask for | `claude_obsidian/checkpoint.py` |
| **Secrets.** Links with a known password or key field are refused, and so is a release archive that contains one | `claude_obsidian/url_safety.py` and `claude_obsidian/release.py` |

Your yes counts for one plan, once, and ends 15 minutes after the plan was made. You give it in Claude Code's own prompt, or with an `approve` command in your own terminal window. Open plans are kept in `~/.local/state/skill-approvals`. The gate stops an AI that makes a mistake. It does not stop one that is told to get past it, or malware that already runs as you. [SECURITY.md](SECURITY.md) has the limits, and what not to put on your allow list.

**Updates.** Claude Code does not update plugins from this marketplace on its own unless you turn that on. To update, run:

```bash
claude plugin marketplace update agricidaniel-claude-obsidian
claude plugin update claude-obsidian@agricidaniel-claude-obsidian
```

<details>
<summary><b>What is tested for this release</b></summary>
<br />


| Where | Status |
|---|---|
| Claude Code 2.1.355 on Linux | Tested on 2026-12-22: 15 sessions with the plugin, four of them with hostile text |
| Command line on Linux and macOS, Python 3.11 to 3.14 | Tested: the full test suite runs in CI |
| The same on Python 3.15 | Tested by hand on Linux on 2026-12-23. CI is set up for it |
| Command line on native Windows | Partly tested: CI runs the read-only parts and the hooks. Writing needs WSL |
| Claude Code on macOS | Untested |
| Claude Code on Windows, and WSL | Untested |
| Codex, OpenCode, Antigravity, Gemini CLI, GitHub Copilot, Grok Build (was Cursor), Devin Desktop (was Windsurf), ZCode | Untested. The skill folders follow each tool's own documentation, and the script that links them is tested on Linux and macOS |

If something breaks on an untested system, please [open an issue](https://github.com/AgriciDaniel/claude-obsidian/issues).

</details>

## Shape the vault to the way you think

<img src="assets/readme/modes.svg" width="1200" height="420" alt="Four ways to file notes: the same new note lands where Generic, LYT, PARA or Zettelkasten would put it, while existing notes never move." />

`wiki-mode` sets how new notes are filed, the way you already like to work. Switching modes changes where new notes go and never moves your old ones.

| Mode | How notes are filed |
|---|---|
| **Generic** (default) | Sources, concepts, entities and sessions |
| **LYT** | Maps of Content and linked atomic notes |
| **PARA** | Projects, Areas, Resources and Archives |
| **Zettelkasten** | Stable IDs, atomic notes and dense links |

More in the [methodology modes guide](docs/methodology-modes-guide.md).

## How it works

1. **Capture.** Sources go into `inbox/`. claude-obsidian keeps an untouched copy of each one, named by its content, before anything is summarized.
2. **Ground.** Each important claim in a note is linked to the source that supports it. Weak or conflicting evidence stays visible instead of being smoothed over.
3. **Compound.** Ask, research, search and lint use what the vault already knows, so every session starts from your notes instead of from zero.

The idea follows [Andrej Karpathy's LLM Wiki pattern](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f): let the AI maintain a wiki you can read, instead of a black box you cannot.

<details>
<summary><b>What it can and cannot read today</b></summary>
<br />

| Input or feature | Support today |
|---|---|
| Local files | Captured and kept as content-addressed copies |
| Images | Metadata, hash, size and dimensions when available |
| PDF and EPUB | Metadata, hash and size; no built-in text extraction yet |
| Web pages and YouTube | Prepared as a plan you approve; fetching needs a separate runner that enforces it. The easy way for a page: **Save to vault** in Obsidian's Web viewer, or the Web Clipper extension, into `inbox/` |
| OCR | Needs an external tool you configure |
| Search (BM25) | Local and deterministic |
| Reranking or remote models | Optional, and only with your explicit consent |
| [DragonScale memory helpers](docs/dragonscale-guide.md) | Optional extra for large vaults: stable page addresses and duplicate checks |
| Obsidian CLI | Optional for reading and search |

</details>

<details>
<summary><b>Command line reference</b></summary>
<br />

From a clone of this repo, the same core is available as a portable command line: `python3 scripts/claude-obsidian.py`. Commands that change files show a plan first and only apply with the plan's hash.

| Command | What it does |
|---|---|
| `vault` | Prints the vault that would be used and what selected it |
| `doctor --vault PATH` | Shows which vault is selected and whether it is ready |
| `init PATH` | Plans, then creates, a new vault |
| `adopt PATH` | Plans, then adopts, an existing Obsidian vault |
| `lint --vault PATH` | Runs the health check. `--limit N` shows at most N findings of each kind |
| `capture plan` / `capture apply` | Checks, then keeps, copies of local sources |
| `transaction recover --vault PATH` | Restores the vault after an interrupted write |
| `bench --queries FILE --vault PATH` | Measures search quality on your own questions |

Run `python3 scripts/claude-obsidian.py --help`, or add `--help` to any command, to see every option.

</details>

## FAQ

<details>
<summary><b>What is claude-obsidian?</b></summary>
<br />

A free, open-source AI second brain for Obsidian: a personal knowledge management (PKM) and AI note-taking system that builds a knowledge graph of plain Markdown. It is a Claude Code plugin (and a set of Agent Skills for other AI tools) that turns your sources into linked, cited notes, answers questions from them, and keeps the vault healthy over time.

</details>

<details>
<summary><b>Is it free?</b></summary>
<br />

Yes. It is MIT licensed with no subscription and no tracking. You use it with your own Claude Code plan, or with another AI tool you already have.

</details>

<details>
<summary><b>Do I need Obsidian?</b></summary>
<br />

No, but it is the nicest way to see the result. The vault is plain Markdown, so any editor works. Obsidian adds Graph view, Canvas maps and Bases tables on top.

</details>

<details>
<summary><b>Is this an Obsidian community plugin?</b></summary>
<br />

No. You don't install it from Obsidian's community plugin list. It is a Claude Code plugin (and a set of Agent Skills for other AI tools) that works on your vault folder. Obsidian opens the result as a normal vault, and no Obsidian plugin is required.

</details>

<details>
<summary><b>Does my data leave my computer?</b></summary>
<br />

Your vault stays on your computer as ordinary files. When you work with it in Claude Code, the notes Claude reads are sent to Claude, Anthropic's model, the same as anything else you open in Claude Code. Web research and remote models are off until you allow them for a task.

</details>

<details>
<summary><b>Will it mess up my existing notes?</b></summary>
<br />

It is built not to. Adopting a vault does not move your notes, every change is shown as a plan before it is applied, and an interrupted write can be rolled back. If you edit a note while Claude is working on it, the write stops instead of overwriting you. Keep normal backups anyway.

</details>

<details>
<summary><b>How is it different from a chat that saves notes?</b></summary>
<br />

Most AI note tools save text and stop. claude-obsidian keeps the original sources, links every claim back to them, connects new notes to old ones, and checks the vault for broken links and gaps. The knowledge compounds instead of piling up.

</details>

<details>
<summary><b>Does it work with Codex, Antigravity, Cursor or Windsurf?</b></summary>
<br />

It is made to. The skills follow the open Agent Skills format. Claude Code gets the full plugin. Codex, OpenCode, Antigravity, Gemini CLI, GitHub Copilot, ZCode, Cursor (now Grok Build) and Windsurf (now Devin Desktop) link the same skills with one setup script. We only test Claude Code ourselves, see [what is tested](#what-it-runs-and-what-it-reaches). To start, see [Install](#install).

</details>

<details>
<summary><b>Good to know: requirements, limits and uninstall</b></summary>
<br />

**Requirements.** Python 3.11 or newer, Claude Code 2.1.336 or newer for the plugin and its hooks (or another Agent Skills host), Obsidian for the visual side, and Bash for the setup scripts. Git is only needed for development or checkpoints.

**Limits.** It is not an automatic transcript recorder, a cloud sync service or a fact checker, and it does not replace backups. PDFs and web pages need extra tools for full text.

**Several computers.** Use one writer machine at a time. The lock that protects a write works on one computer only, so two computers that write at once can create conflicts. See [using a vault on several devices](docs/multiple-devices.md).

**Uninstall.** Removing the plugin never removes your vault. Your notes, sources and Obsidian settings stay yours: `claude plugin uninstall claude-obsidian@agricidaniel-claude-obsidian`. For other AI tools, run `bash scripts/setup-multi-agent.sh --uninstall` first and delete your copy of the repo after that.

</details>

## License and contributing

MIT License, see [LICENSE](LICENSE). The design follows [Andrej Karpathy's LLM Wiki pattern](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f) and uses [obsidianmd/obsidian-skills](https://github.com/obsidianmd/obsidian-skills) as the reference for Obsidian Markdown, Bases and Canvas syntax. See [ATTRIBUTION.md](ATTRIBUTION.md) and [CITATION.cff](CITATION.cff).

Contributions are welcome: read [CONTRIBUTING.md](CONTRIBUTING.md) first and run `make test` before you open a pull request. Report security problems as described in [SECURITY.md](SECURITY.md), and read [PRIVACY.md](PRIVACY.md) for what stays on your machine. Release notes live in the [changelog](CHANGELOG.md), and the [code of conduct](CODE_OF_CONDUCT.md) applies everywhere. AI coding agents working on this repo start at [AGENTS.md](AGENTS.md).

**Thank you** to everyone who has helped. Pull requests: [@Ychris12138](https://github.com/Ychris12138), [@Marcos64s](https://github.com/Marcos64s), [@hphsu](https://github.com/hphsu), [@vinsocci](https://github.com/vinsocci), [@miraclemanza](https://github.com/miraclemanza), [@maartengoet](https://github.com/maartengoet), [@Lion-1209](https://github.com/Lion-1209), [@HectorBernstorff](https://github.com/HectorBernstorff), [@Packetslave](https://github.com/Packetslave), [@CooperSheroy](https://github.com/CooperSheroy), [@yotamleo](https://github.com/yotamleo), [@ketpatil77](https://github.com/ketpatil77), [@tilusnet](https://github.com/tilusnet), [@GPezzuti](https://github.com/GPezzuti), [@STiFLeR7](https://github.com/STiFLeR7), [@xubenqiang](https://github.com/xubenqiang), [@mlubbad](https://github.com/mlubbad), [@twannooitmeer](https://github.com/twannooitmeer). Issue reports: [@RoelKluin](https://github.com/RoelKluin), [@threnard](https://github.com/threnard), [@szrenwei](https://github.com/szrenwei), [@ppuri2](https://github.com/ppuri2), [@cosmos75](https://github.com/cosmos75), [@simonc](https://github.com/simonc).

## Star history

If claude-obsidian helps you, a star helps other people find it.

<p align="center">
  <a href="https://www.star-history.com/#agricidaniel/claude-obsidian&Date">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=agricidaniel/claude-obsidian&type=Date&theme=dark" />
      <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/svg?repos=agricidaniel/claude-obsidian&type=Date" />
      <img src="https://api.star-history.com/svg?repos=agricidaniel/claude-obsidian&type=Date" alt="Star history chart for claude-obsidian: GitHub stars over time" width="720" />
    </picture>
  </a>
</p>

## Author

Built by **[Agrici Daniel](https://agricidaniel.com/about)**, Open-Source AI Marketing Builder, with help from the [AI Marketing Hub Pro](https://www.skool.com/ai-marketing-hub-pro) community.

<img src="assets/readme/credits.svg" width="1200" height="420" alt="Thanks for playing: the three bots dance around the crystal while the credits for AgriciDaniel and the community contributors crawl into the stars, then CONTINUE? asks you to star the repo." />

<p align="center">
  <a href="https://www.youtube.com/@AgriciDaniel"><img src="assets/readme/btn-youtube.svg" width="137" height="44" alt="Claude Code tutorials and demos on YouTube" /></a>
  <a href="https://www.skool.com/ai-marketing-hub"><img src="assets/readme/btn-hub.svg" width="210" height="44" alt="AI Marketing Hub, the free community on Skool" /></a>
  <a href="https://www.skool.com/ai-marketing-hub-pro"><img src="assets/readme/btn-pro.svg" width="155" height="44" alt="AI Marketing Hub Pro" /></a>
</p>
