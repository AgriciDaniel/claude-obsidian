# REST adapter safety contract

The Local REST API is an optional third-party Obsidian plugin. claude-obsidian
does not install it, require it, or use it as a mutation transport.

## Version floor and access

- Use 5.6.0 or newer. It needs Obsidian 1.15.1 or later, and on an older app
  Obsidian does not offer the update. So check the installed plugin version, and
  update the app first when it is too old. Older versions up to 5.5.2 let a crafted path leave the
  vault ([GHSA-h363-vqpq-479g](https://github.com/coddingtonbear/obsidian-local-rest-api/security/advisories/GHSA-h363-vqpq-479g),
  high, 2026-11-27). It is the fourth high severity advisory of 2026, so read the
  [advisory list](https://github.com/coddingtonbear/obsidian-local-rest-api/security/advisories)
  again before each use.
- One API key opens everything, read and write. The README describes no
  read-only key, so read-only use is a rule this client keeps, not one the plugin
  enforces.
- Signed URLs work without the key until they expire, and they are on by default.
  Treat such a link like a password, or turn them off under **Settings, Local REST
  API, Advanced settings, Enable signed URLs**.
- Leave `Allow access to the configuration directory` off. It is off by default,
  and a write there can run code in Obsidian.
- The plugin has its own MCP server with the same key; see
  [mcp-setup.md](mcp-setup.md).

Sources, opened 2026-12-23: the
[plugin README](https://github.com/coddingtonbear/obsidian-local-rest-api), its
advisories and the
[5.6.0 release](https://github.com/coddingtonbear/obsidian-local-rest-api/releases/tag/5.6.0).

## Before use

- Confirm the user installed and enabled the plugin intentionally.
- Read the plugin's current primary documentation and verify the exact API
  version and endpoints instead of relying on remembered examples.
- Keep the listener on loopback by default and store its credential in a
  protected environment or secret manager.
- Never print the credential, embed it in a note, commit it, or place it in a
  reusable command transcript.
- Require normal TLS verification. Do not use `curl -k`,
  `NODE_TLS_REJECT_UNAUTHORIZED=0`, or another process-wide bypass.

## Allowed role

Use a configured REST adapter only for read and search operations that the user
has placed in scope. Validate returned paths and reject traversal or symlink
escapes. A successful HTTP response proves transport behavior, not the truth of
the returned content.

Create, replace, append, patch, move, and delete requests are outside this
adapter contract. Express every vault change as one inspected
`claude-obsidian.transaction.v1` operation so expected hashes, provenance,
journaling, and recovery remain enforced.

If secure TLS or least-privilege access cannot be configured, use direct
filesystem reads or the verified official CLI read surface instead.
