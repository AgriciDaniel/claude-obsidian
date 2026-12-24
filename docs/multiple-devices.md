# Use one vault on several devices

**One machine writes at a time.** Every other device reads. claude-obsidian has
no merge driver, no sync command and no lock that works across machines, so two
machines that write at once can leave conflict copies in your notes.

## What reaches the second device

| How you move the vault | Notes in `wiki/` | Evidence in `.raw/` | Settings and journals (`.claude-obsidian.json`, `.vault-meta/`) |
|---|---|---|---|
| Obsidian Sync or Obsidian Headless | yes | no | no |
| Git with our checkpoints | yes | no, unless you add it on purpose | `.claude-obsidian.json` if you committed it; `.vault-meta/` is ignored |
| Copy of the whole folder, hidden files included | yes | yes | yes |

Obsidian Sync skips every file and folder whose name starts with a dot, except
`.obsidian`. The two evidence ledgers are JSON files in `wiki/meta/ledgers/`. Turn
on **Settings, Sync, Sync all other types** on each device if they do not arrive, and
restart the app, because the setting applies only after that
([Sync settings](https://obsidian.md/help/sync/settings), read 2026-12-23).

## Check a device

```bash
python3 /path/to/claude-obsidian/scripts/claude-obsidian.py doctor --vault /path/to/your-vault
```

- `"ok": true`: the vault is complete here.
- `"raw": false` and `"ok": false`: this is a synced copy without the evidence.

On such a copy you can read, search and ask questions. Do not save, ingest or
repair there, and do not run `adopt` to make the message go away. That would
create a second, empty evidence store.

## Make another machine the writer

1. Finish your work on the old machine. Run `doctor` and
   `transaction recover --vault PATH` there, and let sync settle.
2. Close Obsidian on both machines and pause sync.
3. Copy the whole vault folder with its hidden files, for example:

   ```bash
   tar -C /path/to/parent -czf my-vault.tar.gz your-vault
   ```

   Unpack it on the new machine into a new, empty place. Do not unpack it over a
   synced copy.
4. Run `doctor` on the new machine. Go on only when it says `"ok": true`.
5. From now on write only there. Turn sync back on for one copy per device.

Your vault holds private notes. Move the archive over a channel you trust and
delete it afterwards.

## Rules for daily use

- Let sync finish before and after each save or ingest.
- Do not use the Obsidian app's Sync and `ob sync` on the same device.
- Stop `ob sync --continuous` before you save or ingest, and start it again after.
- Do not write in a vault set to `mirror-remote` or `pull-only`. The first undoes
  local changes and the second never sends them.
- If you find a conflict copy, compare both versions before you delete one. Never
  delete a file in `.raw/` to end a conflict.

Not tested by us: a live Obsidian Sync account, Obsidian Headless, and other cloud
folders. The `doctor` output above was checked on a copy without hidden files.

Sources, opened 2026-12-22: [Sync settings and selective syncing](https://obsidian.md/help/sync/settings)
(2025-11-28) and [Headless Sync](https://obsidian.md/help/sync/headless) (2026-03-03).
The rules for an agent are in
[coordination.md](../skills/wiki/references/coordination.md).
