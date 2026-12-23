# Windows and WSL guide

claude-obsidian supports native Windows as a read-only platform and WSL as the
full-capability platform. This guide covers what works where, why the boundary
exists, and how to unstick WSL when it misbehaves.

## Platform support

| Capability | WSL / Linux / macOS | Native Windows (incl. Git Bash) |
|---|---|---|
| Inspection, dry-run previews, retrieval, read-only `capture queue list` | Yes | Yes |
| Vault writes (`transaction apply`, `init`, `adopt`, `migrate`, `capture apply`, `mode set`) | Yes | No: refused with `UNSUPPORTED_PLATFORM` |
| Mutating capture queue commands (`enqueue`, `claim`, `complete`, `fail`, `prune`) | Yes | No: refused with `UNSUPPORTED_PLATFORM`; tracked in [#151](https://github.com/AgriciDaniel/claude-obsidian/issues/151) |
| Git checkpoints (`checkpoint`) | Yes (WSL, Linux, and macOS) | No |
| Approving a paid, remote or deleting action | Yes | Paid or remote: yes, see [below](#claude-code-hooks-and-python3-on-windows). Deleting history needs vault writes, so WSL |
| Bash setup scripts and shell test suites | Yes | No (POSIX-only) |
| Claude Code hooks (`SessionStart`, `Stop`, `PreToolUse`) | Yes (works out of the box) | Partial: requires `python3` on `PATH`; see [below](#claude-code-hooks-and-python3-on-windows) |

On WSL the Obsidian command is `Obsidian.com`. The detector finds it when the
Windows `PATH` is shared with WSL.

CI runs the read-only parts and the hook commands on Windows. Claude Code itself
on Windows, and WSL, are untested for this release.

Vaults must live on a filesystem with stable file identity: NTFS is fine, but
FAT/exFAT volumes (typical USB sticks) and some network shares are refused with
`UNSAFE_VAULT_IDENTITY`: move the vault to NTFS or work inside WSL.

## Claude Code hooks and python3 on Windows

Each hook in `hooks/hooks.json` is one command string that starts with `python3`.
On Windows, Claude Code
[runs such a command](https://code.claude.com/docs/en/hooks) in Git Bash, or in
PowerShell when Git Bash is not installed. The hooks are written so that both
read them the same way. The shell looks for `python3` on `PATH`.

WSL and most Linux and macOS Python installs have a `python3` command, so hooks
work there without extra setup. On native Windows:

- **Use the [Python install manager](https://docs.python.org/3/using/windows.html)**,
  from python.org or the Microsoft Store. It includes a `python3` command. That page
  calls it a catch for accidental uses, "not meant to be widely used or recommended";
  our hooks do need it, so check `python3 --version` after an update of Python.
- The older full installer from python.org gives you `python.exe` only. It is
  deprecated since Python 3.14, and there will be none for Python 3.16.
- If `python3` opens the Store or is not found, check **Manage app execution
  aliases** in the Windows Start menu, as the same page describes.
- Or run Claude Code from WSL.

Test it with `python3 --version` in the terminal where you start Claude Code.

Without `python3` the hooks do nothing, and claude-obsidian cannot tell you so.

The approval question works in the Bash tool. In the PowerShell tool the hook refuses
the run and names the `approve` command for your own terminal window. After that the
same command works there too.

Without `python3`, or without Git Bash, this happens:

- Without `python3`, the recovery messages and the optional session context are
  missing.
- Claude Code does not ask you before a paid or remote action. The action is
  still refused, because the script checks for your approval itself. Approve it
  in your own terminal window with the `approve` command that the script prints,
  using `python` or `py` instead of `python3`.

Skills and the command line do not depend on the hooks.

## Why writes require WSL

Mutation safety is bound to POSIX directory descriptors: the vault root and
every runtime directory stay pinned for the whole write, so a concurrently
swapped symlink or replaced folder fails closed instead of redirecting the
write (see the [compound vault guide](compound-vault-guide.md)). Native Windows
cannot provide those primitives, so writes are refused up front rather than
silently running with weaker guarantees.

A degraded native-Windows write mode (default-off, behind an explicit
reduced-guarantees flag) is under consideration in
[#151](https://github.com/AgriciDaniel/claude-obsidian/issues/151). If WSL is a
blocker for you, that issue is the place to weigh in.

## WSL troubleshooting

WSL being "installed" does not always mean WSL is working. Symptoms and checks,
roughly in the order worth trying:

| Symptom | Check |
|---|---|
| `wsl --install` completed but `wsl --status` or `wsl -l -v` hangs indefinitely | This field-reported hang has no confirmed cause. Follow Microsoft's WSL hang diagnosis and reporting flow below. |
| `wsl` reports a kernel or version error | Run `wsl --update`, then `wsl --shutdown`, then retry. |
| WSL worked before and stopped after an update or software change | Do not assume a cause. Update Windows and WSL, then follow Microsoft's WSL troubleshooting flow. |
| Approval hash from a native dry-run fails inside WSL with `PLAN_CHANGED` | By design: the approval hash binds the reviewing environment's filesystem identity. Run the dry-run review inside WSL when the apply will happen there; a natively produced `approved_plan_sha256` cannot be replayed from WSL. |
| Writes fail with `UNSAFE_VAULT_IDENTITY` mentioning stable file identity | The vault sits on FAT/exFAT or an unsupported network share. Move it to NTFS, or keep it inside the WSL filesystem. |
| Empty stray operation directories appear at the vault root on `/mnt/c` with iCloud Drive or cloud sync | WSL2 DrvFs (`/mnt/c`) plus desktop cloud-sync clients (such as iCloud Drive for Windows) can race directory renames and leave empty folders matching `.vault-meta/transactions/<op_id>` ([#181](https://github.com/AgriciDaniel/claude-obsidian/issues/181)). Run `python3 scripts/claude-obsidian.py doctor --vault <vault>` in the plugin folder to spot `stray_operation_dirs`, verify they are empty before deleting, and move active vaults off `/mnt/c` cloud-synced folders into native WSL storage. |

WSL troubleshooting checklist:

1. Start with Microsoft's official
   [WSL troubleshooting guide](https://learn.microsoft.com/en-us/windows/wsl/troubleshooting).
2. Confirm virtualization is enabled in BIOS/UEFI and that both "Virtual
   Machine Platform" and "Windows Subsystem for Linux" are enabled. Reboot
   after enabling either feature.
3. Run `wsl --update` from an elevated prompt, then `wsl --shutdown`, and retry
   `wsl --status`.
4. Confirm the hypervisor launch setting is enabled. If a third-party
   hypervisor is installed, use a current version that supports Hyper-V or
   temporarily turn it off while diagnosing the conflict.
5. If WSL still hangs, follow Microsoft's
   [WSL hang data-collection steps](https://learn.microsoft.com/en-us/windows/wsl/troubleshooting-guide#wsl-hangs)
   and file the resulting report with the WSL project. Do not attribute the
   hang to a specific cause without supporting diagnostics.

## Working across the boundary

The supported native-Windows workflow is: inspect and review natively, mutate
inside WSL. Because approval hashes bind to the environment that produced
them, do the reviewed dry-run in the same environment that will run the apply.
Keeping the vault inside the WSL filesystem (rather than on a mounted Windows
drive) avoids both the identity caveats above and cross-boundary performance
overhead.
