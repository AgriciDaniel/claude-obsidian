# Claude Code and Copilot CLI hooks

`hooks.json` registers lifecycle hooks for the portable core.

Use a current Claude Code release for the `compact` and `fork` `SessionStart`
matchers (see the [Claude Code hooks contract](https://code.claude.com/docs/en/hooks)).
Both hooks also need an interpreter reachable as `python3` on `PATH`; see the
[Windows and WSL guide](../docs/windows-wsl.md#claude-code-hooks-and-python3-on-windows)
for native Windows setup.

| Event | Matcher | Behavior |
|---|---|---|
| `SessionStart` | `startup|resume|clear|compact|fork` | Silent by default. With `CLAUDE_OBSIDIAN_SESSION_CONTEXT=1`, resolves a real user vault and emits a bounded (8 KiB), sanitized `wiki/hot.md` data block wrapped in a per-call random-nonce tag. A workspace-configured vault outside that project also requires an exact `CLAUDE_OBSIDIAN_SESSION_CONTEXT_VAULT` path. |
| `Stop` | unsupported/omitted | Emits a bounded, aggregate JSON `systemMessage` when recovery is needed (using O(1) `.vault-meta/active-transactions.json` when present) or when optional `CLAUDE_OBSIDIAN_FOLD_ADVISORY=1` detects unfolded `wiki/log.md` entries at or above 85% of `2^CLAUDE_OBSIDIAN_FOLD_BATCH_EXPONENT` (default exponent `4`, batch size 16). Omits operation identifiers, paths, and note content; otherwise silent. |

Each hook declares a single shell command and a 15-second timeout. Copilot CLI
passes a separate `args` array only for `exec` hooks. The shared command invokes
Python in isolated mode and reads `CLAUDE_PLUGIN_ROOT` from the process
environment inside Python. The plugin path stays outside the shell command and
is used only to locate the adapter script.

The response shapes follow the current [Claude Code hooks contract](https://code.claude.com/docs/en/hooks):
An opted-in SessionStart may add context through stdout, while Stop warnings use the
supported top-level `systemMessage` field. Stop has no matcher because that
event does not support one. Both readers reject symlinked paths and cap their
scan count and output bytes.

Hooks never write knowledge, update `wiki/hot.md`, stage files, commit Git, run
remote calls, or bypass transaction approval. The same workflows remain usable
on hosts that do not support Claude hooks.
