# Claude Code hooks

`hooks.json` is a thin Claude Code adapter around the portable core.

Hooks require a current Claude Code release: the exec-form `command` and
`args` hook shape and the `compact` and `fork` `SessionStart` matchers used below
need it
(see the [Claude Code hooks contract](https://code.claude.com/docs/en/hooks)).
Both hooks also need an interpreter reachable as `python3` on `PATH`; see the
[Windows and WSL guide](../docs/windows-wsl.md#claude-code-hooks-and-python3-on-windows)
for native Windows setup.

| Event | Matcher | Behavior |
|---|---|---|
| `SessionStart` | `startup|resume|clear|compact|fork` | Silent by default. With `CLAUDE_OBSIDIAN_SESSION_CONTEXT=1`, resolves a real user vault and emits a bounded (8 KiB), sanitized `wiki/hot.md` data block wrapped in a per-call random-nonce tag. A workspace-configured vault outside that project also requires an exact `CLAUDE_OBSIDIAN_SESSION_CONTEXT_VAULT` path. |
| `Stop` | unsupported/omitted | Emits a bounded, aggregate JSON `systemMessage` when recovery is needed (using O(1) `.vault-meta/active-transactions.json` when present and valid; without a valid file, past 256 journal entries it warns that the scan limit was reached, names `claude-obsidian transaction prune`, and says to run `transaction recover` or the checkpoint step first if prune finds nothing to remove) or when optional `CLAUDE_OBSIDIAN_FOLD_ADVISORY=1` detects unfolded `wiki/log.md` entries at or above 85% of `2^CLAUDE_OBSIDIAN_FOLD_BATCH_EXPONENT` (default exponent `4`, batch size 16). Omits operation identifiers, paths, and note content; otherwise silent. |

Both are `command` hooks (`timeout: 15` seconds) using an executable plus an argument array and
`${CLAUDE_PLUGIN_ROOT}` only to locate plugin code. They do not use the plugin
cache as a vault.

The response shapes follow the current [Claude Code hooks contract](https://code.claude.com/docs/en/hooks):
An opted-in SessionStart may add context through stdout, while Stop warnings use the
supported top-level `systemMessage` field. Stop has no matcher because that
event does not support one. Both readers reject symlinked paths and cap their
scan count and output bytes.

Hooks never write knowledge, update `wiki/hot.md`, stage files, commit Git, run
remote calls, or bypass transaction approval. The same workflows remain usable
on hosts that do not support Claude hooks.
