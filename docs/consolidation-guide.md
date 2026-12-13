# Multi-source consolidation guide

How to merge several vaults, or one vault plus a pile of exported notes, into
one claude-obsidian vault without losing data, leaking data, or breaking the
link graph. These are working practices, not commands that run by
themselves. Where the product has a tool for a step, the step names it.

The practices come from a community proposal by @HeroiDeComic
([#108](https://github.com/AgriciDaniel/claude-obsidian/issues/108),
[#109](https://github.com/AgriciDaniel/claude-obsidian/pull/109)).

## The loop

Run the same loop once per source. Never merge all sources at once: a failed
wave should be one revert, not an investigation.

```
copy forward -> dedup -> weave -> lint -> commit
```

1. **Copy forward only.** Read the source and never modify it. Keep every
   source untouched until the whole migration is verified; it is your
   rollback. To prove a source was not changed, record a hash manifest before
   and after and compare them:

   ```bash
   (cd <source> && find . -type f -exec sha256sum {} + | sort) > before.txt
   ```

   On macOS use `shasum -a 256` instead of `sha256sum`. Adopting an existing
   Obsidian vault plans first and does not move notes; capturing files keeps
   content-addressed copies and never removes the inbox original. The
   [installation guide](install-guide.md) shows both workflows.

2. **Dedup by normalized title, not by identifier.** Two vaults describing
   the same thing rarely share an ID but usually share a title. Compare titles
   in lowercase with diacritics and punctuation removed. Before diffing a
   candidate pair, normalize line endings, or CRLF and LF noise makes
   identical notes look different:

   ```bash
   diff <(tr -d '\r' < a.md) <(tr -d '\r' < b.md)
   ```

3. **Weave, do not just copy.** A page with no inbound links is invisible to
   later retrieval. Link every imported page from the relevant index or map
   of content, and point any hierarchy property at an existing note, never
   at a folder name.

4. **Lint after every wave.**

   ```bash
   python3 scripts/claude-obsidian.py lint --vault <vault>
   ```

   The report lists broken links and orphans. Classify before fixing:
   calendar dates and pages you plan to write are legitimate dangling links.
   List them in `.vault-meta/lint-allowlist.txt` (one target or glob per line)
   instead of editing the notes that mention them. What remains is either
   broken (fix it) or a writing backlog (record it).

5. **Commit per wave, with a map.** One commit per source or wave, plus a
   small `old-path,new-path` CSV committed alongside it. A reversible map is
   what makes an aggressive migration safe.

## Sensitive sources

When a source holds anything private (personal notes, client data,
identifiers), the copy step needs more care:

- **Dry run first.** Any script you write for the migration should copy
  nothing unless given an explicit apply flag, and should print what it would
  do by default. claude-obsidian's own vault commands follow the same plan,
  review, apply pattern.
- **Scan before you stage.** Check copied files for secrets and your own
  identifier formats before `git add`. A file that fails goes back out of the
  destination; it is not committed "to fix later". The
  [privacy perimeter](privacy-perimeter.md) adds the same check at
  `git commit` time as a last guard rail.
- **Commit the index, not the payload.** Consider versioning the taxonomy and
  index notes while keeping verbatim sensitive content untracked or in an
  ignored folder.
- **Slow the operator down.** The usual failure is a person approving one
  sensitive folder after another in a single sitting. Require retyping the
  folder name to confirm, and leave time between sensitive waves.

Pattern scanning is not enough on its own. Regular expressions catch
well-formed identifiers; they miss reformatted numbers, names, addresses, and
real data presented as an example in templates or course material. For
anything you publish or back up off the machine, exclude whole example and
case-study folders instead of trusting a scrub. With the perimeter, list
those folders in `perimeter-paths.txt`.

Two operational notes:

- A `.gitignore` pattern with a trailing slash (`name/`) only matches a
  directory that exists, so `git check-ignore name` reports it as not ignored
  before the folder is created. If you verify ignores ahead of time, add both
  `name` and `name/`.
- Do not run third-party installers or CLIs from inside an air-gapped vault;
  some run `git init` or add remotes in the current directory.

## Merge governance

Decisions about which duplicate wins, what gets renamed and what gets
quarantined need a record, or the next migration argues them again. Keep two
notes in the vault and commit them with each wave:

- **A dedup ledger.** One line per merge decision: the pair, the winner, the
  rule that decided it, and the date. Declare source precedence once at the
  top (`source A > source B > source C`).
- **A pending-decisions note.** Anything that needs a human judgment
  (ambiguous personal data, conflicting versions of the same reference, bulk
  moves of sensitive records) is parked there with enough context to decide
  later. The loop keeps going, and each resolved item records who decided and
  why. An empty pending note is the definition of done.

## Parallel work

If several agents help with a wave, keep them draft-only and apply each
logical change as one reviewed transaction, as described in the
[transaction contract](../skills/wiki/references/operation-transactions.md).
Do not let parallel workers write pages directly.
