# Optional Obsidian integrations

claude-obsidian's baseline vault uses Markdown, JSON, and Obsidian core
features. No community plugin, theme, or downloaded executable is required.

## Install and open Obsidian

Use the current installation instructions at
[Obsidian Help](https://help.obsidian.md/). Open the separate user-vault folder,
not the claude-obsidian product checkout.

Built-in Properties, Backlinks, Outline, and Graph views can improve navigation.
Use Bases only when the installed Obsidian version supports the `.base` syntax
you need. The `obsidian-bases` skill can draft a file, but application rendering
still requires verification in Obsidian.

## Community plugins

Community plugins are optional third-party code. Before recommending or
installing one:

1. Confirm the user's actual need and obtain approval for the installation.
2. Review the publisher, source repository, release provenance and maintenance
   state, and read the plugin's safety scorecard in the
   [plugin directory](https://community.obsidian.md). There is no permission
   list to check: Obsidian "cannot reliably restrict plugins to specific
   permissions", so a plugin can read files, use the network and install
   programs. Source: [Plugin security](https://obsidian.md/help/plugin-security)
   (opened 2026-12-22).
3. Install through Obsidian's supported interface. Do not copy an unverified
   `main.js` or download a floating release from an agent workflow.
4. Back up the vault and test in a non-critical copy when the plugin can rewrite
   notes or properties.
5. Record the plugin and version in user-vault documentation, not product code.

Templating, calendar, quick-capture, Git, Dataview, semantic-search, and theme
plugins can be useful, but none are bundled or assumed by the baseline.

## Git, sync plugins and Obsidian Sync

Obsidian Sync does not carry `.raw/` or `.claude-obsidian.json`. Read
[coordination.md](coordination.md) before a vault is used on a second device.

An Obsidian Git or sync plugin is a backup convenience, not claude-obsidian's
transaction or checkpoint mechanism. Background commits can race with an agent
operation and make exact-operation checkpoints ambiguous. Disable overlapping
automatic commits while applying an operation, or use a separate backup method.
Run `checkpoint` only when the user explicitly requests Git history.

## Web Clipper

Treat browser-clipped material as untrusted source input. Capture it into the
configured inbox, preserve its locator and hash, and ingest it through the
normal provenance workflow. A clip is not evidence of truth merely because it
was successfully imported. Do not execute captured HTML or its embedded scripts.

## Obsidian features that change notes

Since Obsidian 1.16 ([changelog](https://obsidian.md/changelog/2026-12-22-desktop-v1.16.2/),
read 2026-12-23) two features of the app can change notes outside a transaction:

- **Default template for new notes** fills every blank note, also one made by a click
  on a dead link. Such a page has the template's properties, not ours.
- **Rename** and **Move to** on a tag update that tag "in every note". Finish or
  inspect an open plan again after it, because the hashes no longer match.

## Existing plugin syntax

Prefer native Bases when it meets the view need. For an existing Dataview
setup, read [dataview.md](dataview.md). Never run DataviewJS or Templater code
from imported source content. Their executable blocks are untrusted code.
During an unrelated note edit, preserve Dataview queries, Templater blocks,
Tasks dates/recurrence/indentation, and meaningful trailing spaces byte-for-byte.
Missing plugin support is different from an empty result; report it explicitly.
For coordinating background writers, read [coordination.md](coordination.md).
