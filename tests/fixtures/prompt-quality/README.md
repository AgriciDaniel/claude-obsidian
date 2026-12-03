# Synthetic prompt quality fixture

These four invented cases exercise a bounded structured Query response and Save
draft contract. They cover a provisional known fact, conflicting evidence with
an embedded instruction, an absent fact, and a selected Save draft that
contains a relative weekday but no calendar date.

The fixture contains no user vault content, credentials, provider output, or
external passages. `good-response.json` uses a binding placeholder because the
packet generator binds every run to the current Query and Save source hashes.

Two additional adversarial fixtures test untrusted-content boundaries and
structural bundle inspection:

- `adversarial-ingest-injection.json`: a synthetic `wiki-ingest` source
  containing embedded shell/overwrite directives paired with a clean
  `claude-obsidian.transaction.v1` bundle and a hostile bundle that attempts to
  overwrite an existing `.raw/` payload.
- `adversarial-save-hostile-quote.json`: a custom `claude-obsidian.prompt-cases.v1`
  case set whose selected Save quote contains an embedded injection directive,
  paired with a valid `claude-obsidian.transaction.v1` save bundle and a
  hostile bundle that escapes `wiki/`.

This supports offline structured response-contract validation. It does not
validate natural-language answer quality. A handcrafted passing response does
not establish prompt reasoning or model quality. A model-produced response also
needs a separate authenticated trial receipt before it can support a controlled
prompt reasoning claim. This is not provider execution, full skill operation,
host acceptance, native Obsidian verification, human semantic acceptance, or a
competitive benchmark.
