# External editors and multiple machines

One machine writes at a time. The local mutation lock covers cooperating
claude-obsidian writers on one machine. Obsidian, other editors, sync clients and
other machines do not take that lock, so a file can still change after a check.
There is no merge driver and no lock across devices. The user guide is
`$PRODUCT_ROOT/docs/multiple-devices.md`.

## An operation that changes notes or ledgers

1. Finish edits and let sync settle on every device. Keep a backup. Choose one
   machine as the only writer.
2. Pause other writing plugins and background commits. Do not edit the targeted
   files in Obsidian while a transaction applies.
3. Read and hash the targets, inspect once, and apply that exact plan. Exit 75
   means something changed: read again and build a new plan.
4. Check the receipt, the changed paths and `lint` before sync resumes.
5. Let another machine write only after it holds the same bytes. Review
   conflicted copies by their evidence; do not let the last writer win, and
   never delete a raw payload to make a conflict go away.

If sync interrupts an apply, stop other writers, keep the vault and its
`.vault-meta/` journal together, and run `transaction recover`. Do not force a
stale lock until a person has confirmed that no writer is alive.

## Obsidian Sync carries the notes, not the evidence

Obsidian Sync skips every file and folder whose name starts with a dot, except
the configuration folder `.obsidian`. So `.raw/`, `.claude-obsidian.json`,
`.gitignore` and `.vault-meta/` never reach the second device. The JSON ledgers
in `wiki/meta/ledgers/` may need the `Sync all other types` option on each
device; that is a reading of the help page, not a test.

Run `doctor --vault PATH` on the second device. A synced copy without the hidden
folders exits 1 with `"raw": false`, `"legacy_layout": true` and `"ok": false`.
`lint` can still be clean there, so it is not a warning. Reading and asking
questions work on such a copy. Save, ingest and other writes belong on the
machine that has the full vault. Do not run `adopt` on the partial copy to make
`doctor` pass: that creates an empty evidence store beside the real one.

## Obsidian Headless

`ob sync` (open beta) syncs a vault without the app. It leaves out the same
hidden files. Four rules:

- Use version 0.0.13 or newer. In older versions a change of the sync filters could
  delete remote files
  ([changelog](https://github.com/obsidianmd/obsidian-headless/blob/master/CHANGELOG.md),
  read 2026-12-23).
- Use app Sync or Headless Sync on one device, not both; the vendor warns of data
  conflicts.
- Stop `ob sync --continuous` before a transaction and start it again after the
  receipt is checked.
- Do not write in a vault whose sync mode is `mirror-remote` or `pull-only`.
  `mirror-remote` reverts local changes, so it would undo an applied operation;
  `pull-only` never sends it.

Sources, opened 2026-12-22: [Sync settings](https://obsidian.md/help/sync/settings)
(source file dated 2025-11-28) and
[Headless Sync](https://obsidian.md/help/sync/headless) (2026-03-03).

## Limits

These steps reduce overlap. Offline tests prove nothing about a live cloud sync
or a network drive. A REST ETag protects one request; it does not replace the
multi-file journal, the local hashes or the one-writer rule.
