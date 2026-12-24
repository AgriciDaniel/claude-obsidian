# Claude Code hooks

`hooks.json` is a thin Claude Code adapter around the portable core.

Hooks require a current Claude Code release for the `compact` and `fork`
`SessionStart` matchers used below
(see the [Claude Code hooks contract](https://code.claude.com/docs/en/hooks)).
Both hooks also need an interpreter reachable as `python3` on `PATH`; see the
[Windows and WSL guide](../docs/windows-wsl.md#claude-code-hooks-and-python3-on-windows)
for native Windows setup.

| Event | Matcher | Behavior |
|---|---|---|
| `SessionStart` | `startup|resume|clear|compact|fork` | Silent by default. Inside a vault it shows a recovery message when an earlier write was interrupted, because `Stop` does not run after an interrupt. With `CLAUDE_OBSIDIAN_SESSION_CONTEXT=1`, resolves a real user vault and emits a bounded (8 KiB), sanitized `wiki/hot.md` data block wrapped in a per-call random-nonce tag. A workspace-configured vault outside that project also requires an exact `CLAUDE_OBSIDIAN_SESSION_CONTEXT_VAULT` path. |
| `Stop` | unsupported/omitted | Emits a bounded, aggregate JSON `systemMessage` when recovery is needed (using O(1) `.vault-meta/active-transactions.json` when present and valid; without it, past 256 journal entries the message names the `transaction prune` preview and the recovery command). Stays silent while the host reports running background tasks, because an open write is normal then. Also reports when optional `CLAUDE_OBSIDIAN_FOLD_ADVISORY=1` detects unfolded `wiki/log.md` entries at or above 85% of `2^CLAUDE_OBSIDIAN_FOLD_BATCH_EXPONENT` (default exponent `4`, batch size 16). Omits operation identifiers, vault paths, and note content; otherwise silent. |
| `PreToolUse` | `Bash` and `PowerShell`, only for commands that name `approval_gate`, `skill-approvals`, `--plan` or `APPROVAL_TICKET=`; and every `Write`, `Edit`, `MultiEdit` and `NotebookEdit` | Asks the person in Claude Code's own prompt before a paid, remote or deleting action of this plugin runs, and adds the one-time ticket the script needs. In bypass mode, `dontAsk` and `claude -p` it gives no approval and names the `approve` command for the person's own terminal window; for a plan in the PowerShell tool it names the Bash tool or `approve`. Of a file write it reads only the path, and refuses the approval folder. This stops a mistaken agent, not one that is told to get past it: see [SECURITY.md](../SECURITY.md#approval-gate). It also refuses, without a question, a shell command that contains `skill-approvals` or `APPROVAL_TICKET=`, or `approval_gate` together with the word `approve`, in any project and also when the command has nothing to do with this plugin, such as a test run of a file with that name. Claude Code calls this filter "best-effort" and removes `NAME=value` at the start of a command before it compares, so a few such commands do not reach the hook; the ticket check in the script is the real stop. It has no opinion on other commands, and it fails open: without a ticket the script itself refuses. State lives in `~/.local/state/skill-approvals`. |

All are `command` hooks (timeouts of 10 or 15 seconds) written as one command string,
because Copilot CLI ignores a separate argument list next to `command` and
denies a tool call when a `PreToolUse` hook crashes. The
two status hooks hold no shell characters, so they read the same in `sh`, Git
Bash and PowerShell, and Python takes the plugin folder from the
`CLAUDE_PLUGIN_ROOT` environment variable. The approval hook uses the form
shared by all our plugins and always ends with exit 0.
Tested in `sh` on Linux; the Windows CI job runs all three in Git Bash and
PowerShell. Copilot CLI and
Codex as plugin hosts are untested. The hooks do not use the plugin cache as a
vault.

The response shapes follow the current [Claude Code hooks contract](https://code.claude.com/docs/en/hooks):
An opted-in SessionStart may add context through stdout, while Stop warnings use the
supported top-level `systemMessage` field. A SessionStart that has a recovery
message sends JSON with both fields. Stop has no matcher because that
event does not support one. Both readers reject symlinked paths and cap their
scan count and output bytes.

When the system refuses a path, because it is too long or may not be entered, both
status hooks stay silent and end with exit 0.

Hooks never write knowledge, update `wiki/hot.md`, stage files, commit Git, run
remote calls, or bypass transaction approval. The same workflows remain usable
on hosts that do not support Claude hooks.
