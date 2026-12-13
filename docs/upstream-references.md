# Reconciling upstream references

`config/upstream-references.json` records the primary repository revisions
reviewed on 2026-10-17, the official host/API/Obsidian web documentation
reviewed on 2026-11-27, inspected paths, license boundaries, local references,
and intentional divergences. These are dated source observations, not installed
runtime versions or current-head claims. This update imports no upstream code,
fixture corpus, branding, or substantial prose.

Check local fallback hashes before reviewing a change. A hash mismatch means
local text needs reconciliation; it is not permission to restore old text.
Compare a proposed upstream revision against the pinned revision using an
explicitly requested network read. Review behavior, source authority, license
changes and application compatibility before moving a pin. Never download and
replace skills automatically. Keep the 15-skill interface and transactional
vault boundary unless a separately reviewed design changes them.

When updating a reference, record the candidate SHA, exact inspected paths,
retrieval date, native evidence when available, and new intentional divergences.
Then update affected local hashes and run the reference-example tests plus
package/contracts checks. Moving a pin without reviewing content is not an
upstream refresh. No scheduler or installation is implied by this manifest.

MIT references still require their notices for copied substantial portions.
Templater is an interoperability target under AGPLv3; do not copy its code into
this MIT product without a separate license decision. Smart Connections uses a
custom restricted license, so its implementation is excluded from copying.
Web Clipper's marketing assets are outside its source-code MIT grant. A skill
mentioning Knap grants no license to Knap itself, which was not inspected.

Known disagreement: official Bases Help describes date differences in
milliseconds while the 1.9.3 changelog and upstream skill describe a Duration.
The recorded `obsidian.d.ts` excerpts do not include a Duration definition and
are not cited for either side. Preserve this as unresolved until supported
native app tests exist.
The local Defuddle skill intentionally stops at inert plans/filesystem capture,
even when an upstream recipe would run the CLI. Local transaction, no automatic
installation, selected-vault and network-consent rules remain authoritative.

## Official platform and runtime references (checked 2026-11-27)

`primary_web_sources` in `config/upstream-references.json` also tracks official
specification and host documentation verified on 2026-11-27:

- Agent Skills specification: [agentskills.io](https://agentskills.io)
- Gemini CLI skills, extensions, hooks, and `GEMINI.md`:
  [skills](https://geminicli.com/docs/cli/skills/),
  [extensions](https://geminicli.com/docs/extensions),
  [hooks](https://geminicli.com/docs/hooks),
  [GEMINI.md](https://geminicli.com/docs/cli/gemini-md/)
- Antigravity documentation: [antigravity.google/docs](https://antigravity.google/docs)
- Gemini API models and embeddings:
  [models](https://ai.google.dev/gemini-api/docs/models),
  [embeddings](https://ai.google.dev/gemini-api/docs/embeddings)
- Obsidian CLI and Bases functions:
  [CLI](https://help.obsidian.md/cli),
  [Bases functions](https://help.obsidian.md/bases/functions)

## Obsidian Bases date arithmetic audit note

The [Help syntax](https://obsidian.md/help/bases/syntax) checked 2026-10-17
describes date differences in milliseconds. The official
[1.9.3 changelog](https://obsidian.md/changelog/2025-06-26-desktop-v1.9.3/)
describes a Duration, and the pinned upstream skill also uses a Duration field.
The recorded excerpts of the
[API types at the reviewed commit](https://github.com/obsidianmd/obsidian-api/blob/9abd9605ce081383674aae1ed111c456edde0688/obsidian.d.ts)
do not include a Duration definition, so they are not cited for either reading.
No native app observation in this update resolves that disagreement.

These retained millisecond expressions are candidates for an isolated test,
not a compatibility guarantee:

```yaml
formulas:
  age_days: '((now() - file.ctime) / 86400000).round(0)'
  days_until: 'if(due_date, ((date(due_date) - today()) / 86400000).round(0), "")'
```

Compare direct subtraction/division, the Duration day field, and explicit
`number(date)` subtraction using one-day, multi-month, negative, and missing
values. Record app version, timezone, expression, actual value/type, and errors
using [native-conformance.md](native-conformance.md). Do not rewrite existing
formulas or assert that any candidate is correct before that check.

## Obsidian link resolution references (checked 2026-12-13)

`primary_web_sources` also records the official
[Internal links](https://obsidian.md/help/links),
[Aliases](https://obsidian.md/help/aliases) and
[Settings](https://obsidian.md/help/settings) Help pages. They are the
documented source for the lint engine's link resolution order, which is
written out in `skills/wiki-lint/references/link-resolution.md` together with
the rules those pages confirm, the rules they do not state, the known
divergence for extensionless `.canvas` and `.base` links, and the possible
divergence for relative path links written without `./` or `../`. No native
app observation backs the unstated rules yet.
