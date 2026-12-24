# External read transports

The portable baseline reads vault files directly. The official Obsidian CLI is
an optional read surface when runtime probing reports it usable. MCP servers and
REST plugins are optional third-party integrations, never prerequisites.

## Selection policy

1. Prefer direct filesystem reads for portability and least privilege.
2. Use the official Obsidian CLI read-only when `detect-transport.sh --peek`
   reports it usable.
3. Consider an MCP or REST adapter only when the user needs a capability the
   first two choices cannot provide and explicitly approves installation.
4. Keep all vault mutations in a claude-obsidian operation transaction. An
   external transport must not bypass expected hashes, journaling, or recovery.

## The server in the Local REST API plugin

The Local REST API plugin serves MCP itself at `https://127.0.0.1:27124/mcp/`.
Its README says that third-party MCP servers for Obsidian "are no longer
necessary". If the user wants MCP and accepts that plugin, prefer this one over
a second package.

- Require version 5.6.0 or newer, which needs Obsidian 1.15.1 or later;
  [rest-api.md](rest-api.md) has the advisory.
- The one API key also opens the write and delete tools. Allow only the read and
  search tools in the host's own permission settings, and tell the user that the
  key itself is not read-only.
- The plugin makes its own certificate authority. Point only this client at it (for
  example `curl --cacert obsidian-local-rest-api.crt`) before you trust it for the
  whole computer. Do not turn verification off, and do not switch to the plain HTTP
  port to avoid it.
- Let the user add the key to the host's configuration. It does not belong in a
  command that you type, or in a tracked `.mcp.json`.

Source, opened 2026-12-23: the
[plugin README](https://github.com/coddingtonbear/obsidian-local-rest-api).

## Third-party review

Installation recipes, package names, flags, and permissions change. Consult the
adapter's current primary documentation before use, pin a reviewed version,
and verify publisher and source. Do not execute floating `latest` packages,
unverified downloads, or opaque install scripts from this reference.

For any adapter:

- grant access only to the selected vault;
- bind network listeners to loopback unless the user has designed and approved
  authenticated remote access;
- keep tokens out of notes, shell history, logs, and repository files;
- preserve TLS verification rather than using global bypass environment flags;
- default to read-only and test with non-sensitive data;
- document what data can leave the machine and how to disable the adapter.

Loopback binding reduces exposure but does not make disabled certificate
verification or leaked bearer tokens safe.

## Verification

Report adapter readiness only after a harmless read probe succeeds. Binary or
configuration presence alone means `available`, not `verified`. If a probe
fails, fall back to filesystem reads without changing mutation semantics.
