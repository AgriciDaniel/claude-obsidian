# Capacity and recovery

Inspect the selected vault before a large operation:

```bash
CORE="/path/to/claude-obsidian/scripts/claude-obsidian.py"
VAULT="/path/to/your-vault"
python3 "$CORE" capacity --vault "$VAULT"
```

This reads status without changing the vault. Keep ledger bytes, raw archive
bytes, page count, and retrieval chunk count distinct when measuring capacity.
No page-count promise or constant latency follows from a passing small fixture.
Benchmark representative small, medium, and large copies on the target machine;
retain elapsed time, memory, index size, cancellation outcome, and recovery time.

Canonical source and claim ledgers must fit the 16 MiB reader/writer limit.
Transactions preflight them and reject growth with `LEDGER_CAPACITY_EXCEEDED`.
`lint` reports an over-limit ledger as one `VAULT_FILE_TOO_LARGE` provenance
error that points to the recovery steps below; an existing source ledger that
cannot be read is not also reported as missing.
Do not remove evidence, lower fidelity, or disable validation to get under the
limit. A formatting-heavy legacy ledger may be compacted losslessly:

```bash
python3 "$CORE" capacity compact --vault "$VAULT" \
  --operation-id capacity-reviewed
# Set APPROVAL_SHA256 to the reviewed approved_plan_sha256.
python3 "$CORE" capacity compact --vault "$VAULT" \
  --operation-id capacity-reviewed \
  --approved-plan-sha256 "$APPROVAL_SHA256" --apply
```

Keep a complete recoverable vault backup before repair. Review the operation's
paths and hashes. This repair reads legacy inputs only up to 64 MiB and changes
JSON formatting, preserving every record and source identity. It rewrites only
ledgers that `capacity` reports as `near_capacity` (at least 85% of the limit)
or `over_capacity`; smaller ledgers are left byte-for-byte unchanged and a vault
with none is a `noop`. If the compact canonical representation still exceeds
16 MiB, it fails with `LEDGER_MIGRATION_REQUIRED`, refusing early when even
removing all whitespace could not fit. Stop and retain the data; automated
sharding and record eviction are not implemented. An arbitrary size increase
would need reader, writer, journal, memory, and rollback evidence together.

The compaction is an ordinary transaction, so inspection runs the same semantic
provenance validation as any ledger write. If the vault drifted out of band,
for example a `.raw/` source edited after ingest so its recorded
`content_sha256` no longer matches, inspection refuses the plan with
`INVALID_PROVENANCE_LEDGER` even though only formatting would change. Do not
bypass validation. Recover through a normal reviewed transaction that writes a
corrected ledger in compact form (one JSON line with no insignificant
whitespace), with the expected hash of the current ledger and an approved plan.

Writers determine how long the savings last. `migration_bundle` (`migrate`)
now writes canonical ledgers in that compact form. The `init`/`adopt` planner
in `claude_obsidian/vault_ops.py` and hand-written bundles may still write
indented JSON; that is valid, and compaction becomes relevant only once such a
ledger approaches the limit.

One content/predecessor file is bounded at 64 MiB; one operation's new content or
recovery backups at 128 MiB; writes at 1,024. These storage ceilings are distinct
from stricter ledger limits and from practical operating capacity. Split large
work at a logical boundary and inspect each bounded operation. Never split a
single coupled workflow into unreviewed per-file applies.

For an interrupted operation, stop competing writers and retain the selected
vault with its `.vault-meta/` journals and backups. Then use:

```bash
python3 "$CORE" transaction recover --vault "$VAULT"
```

Recovery may roll back an incomplete apply. Do not delete journals to hide an
error or overwrite changed files by hand. Exit 75 requires a fresh read and plan.
If an existing replacement target was deleted after an interrupted apply,
recovery leaves it absent, retains the journal as `rollback-failed`, and returns
`ROLLBACK_FAILED`. Review the external deletion and retained backup before
authorizing a separate restoration; recovery does not silently recreate it.
Use `--force-stale-lock` only after independently establishing that no writer
is active. A person has to approve it, see below. The capture queue has a separate explicit recovery interface; it is
not a way to bypass the transaction lock. See
[coordination.md](../skills/wiki/references/coordination.md) for external edits
and multi-machine limits.

## Commands that a person has to approve

`transaction prune --apply` and `capture queue prune --apply` delete records for
good. `--force-stale-lock` can remove the lock of a writer that is still active.
Start them with `python3 -I`, so that the approved run stays isolated from other
Python code too. These commands never act on their own word. The first run changes nothing: it
prints a plan and exits 3. For a deletion the plan shows the number of records and
the names of the first six; for a lock it shows that lock. The approval covers the
exact full list, also the names that are not shown. The command without `--apply`
gives the total and the oldest 50 names. Then either

* in Claude Code with the plugin, the agent runs the printed
  `approval_gate.py run PLAN_ID` command and Claude Code asks you, or
* you open your own terminal window, run the printed
  `approval_gate.py approve PLAN_ID` command, and type the name of the vault
  folder. A `!` command inside Claude Code has no terminal and is refused.

A plan works once and ends 15 minutes after it was made, however late you approve it. If a record or the lock changed in the
meantime, it is refused and you make a new one. Without `--apply`, prune only
lists what it would delete and asks nobody. When there is nothing to delete or no
lock to remove, nobody is asked either. A scheduled job cannot approve itself, so
prune by hand. Plans and tickets are kept in `~/.local/state/skill-approvals`.

## Checkpoint operations that share files

Every save rewrites the index, the log, and the hot context. After two saves the
first no longer matches the live files, and the second alone would commit an
index that links a note Git does not have. `checkpoint` refuses both cases and
prints the command that commits them together:

```bash
python3 "$CORE" checkpoint FIRST_ID SECOND_ID --vault "$VAULT"
```

The order of the IDs does not matter. Each file must hold the bytes of the last
listed operation that wrote it. An interrupted checkpoint is finished by running
the same command again. If its commit never reached the branch and you committed
something else in the meantime, that attempt is dropped and the checkpoint is
built again on your commit, with all the usual checks. Earlier work that is
already in Git, by checkpoint or by your own commit, is not asked for, also when
you edited a note before or after that commit. An edit you did not commit stays
out of the checkpoint. A file counts as in Git when HEAD holds what the
operation wrote, or other bytes first committed after it (by author date).

`transaction prune` deletes the records this check reads. When an earlier change
has no record left, the result carries a `history_note` that names the files.
Review `git status` then. Checkpoint before you prune.

A checkpoint stops with `GIT_FILTER_CONFIGURED` when the Git config of the vault
sets a filter (`filter.<name>.clean`, `smudge` or `process`, as git-crypt does).
Git would run that command on your notes, and a vault you got as an archive or a
synced folder brings its config along. If the filter is yours, commit by hand.
Hooks, file monitors, diff and merge drivers, and signing programs from that config
do not run in a checkpoint, and a missing object is an error, not a download.

## The vault in a project config

Every plan names the vault it is about in `vault_root` and how it was chosen in
`selection_source`. A `.claude-obsidian.json` may choose its own folder or a
folder inside it. If it points anywhere else, also through a link, every command
stops with `VAULT_OUTSIDE_WORKSPACE` (exit 2), reads and previews too. A downloaded
project could otherwise bring your private notes into its session, or send writes
to them. To use such a vault, name it with `--vault`, or set
`CLAUDE_OBSIDIAN_VAULT` once for all projects.
