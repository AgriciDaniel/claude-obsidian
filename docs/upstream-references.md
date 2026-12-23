# Reconciling upstream references

`config/upstream-references.json` records the primary repository revisions and
official web pages reviewed, inspected paths, license boundaries, local
references, and intentional divergences. Each entry has its own `checked_on`
date and a `recheck_by` date: 90 days later for app behavior and model facts,
180 days later for stable specifications. On 2026-12-22 the pins for
`obsidianmd/obsidian-skills` (formerly `kepano/obsidian-skills`),
`kepano/defuddle` and `obsidianmd/obsidian-api` moved after their changes were
read, and on 2026-12-23 the one for `coddingtonbear/obsidian-local-rest-api`; the
other six keep their 2026-10-17 review. These are dated source observations, not installed
runtime versions or current-head claims. This update imports no upstream code,
fixture corpus, branding, or substantial prose.

Check local fallback hashes before reviewing a change. A hash mismatch means
local text needs reconciliation; it is not permission to restore old text.
Compare a proposed upstream revision against the pinned revision using an
explicitly requested network read. Review behavior, source authority, license
changes and application compatibility before moving a pin. Never download and
replace skills automatically. Keep the skill interface and transactional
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
  [CLI](https://obsidian.md/help/cli),
  [Bases functions](https://obsidian.md/help/bases/functions)
  (both checked again on 2026-12-22)

## Obsidian Bases date arithmetic (checked 2026-12-22)

Subtracting two dates gives a duration. The older "milliseconds" wording in
Help was a mistake that Obsidian fixed on 2026-10-23 in
[obsidian-help commit 37b239bf6](https://github.com/obsidianmd/obsidian-help/commit/37b239bf6be34e6f4c53e7ec61606a3d9e117238).
The [1.9.3 changelog](https://obsidian.md/changelog/2025-06-26-desktop-v1.9.3/),
the [official Bases skill](https://github.com/obsidianmd/obsidian-skills/blob/43d0e1faa2c671b07264cfd5e2406d6f5745eba5/plugins/obsidian/skills/obsidian-bases/SKILL.md)
and `DurationValue` in the
[API types](https://github.com/obsidianmd/obsidian-api/blob/3dd534d82a0bba0cc383657c95d83fa351646d72/obsidian.d.ts)
agree. Read a field first, then round:

```yaml
formulas:
  age_days: '(now() - file.ctime).days.round(0)'
  days_until: 'if(due_date, (date(due_date) - today()).days.round(0))'
```

Earlier releases of this package listed formulas that divided the difference by
a number of milliseconds. The official skill marks that form as wrong. This
package has not run either form in the app; use
[native-conformance.md](native-conformance.md) to record such a run.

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

## Obsidian app and canvas facts (checked 2026-12-22)

- Scripted CLI floor: [1.15.1](https://obsidian.md/changelog/2026-11-12-desktop-v1.15.1/)
  (2026-11-12) fixed slow commands that printed nothing when run from a script.
  The [CLI Help page](https://obsidian.md/help/cli) covers setup and the
  `Obsidian.com` wrapper on Windows.
- Web pages on a canvas are embedded live, not as a preview:
  [Canvas Help](https://obsidian.md/help/plugins/canvas) (2026-11-12) and the
  [1.16.2 changelog](https://obsidian.md/changelog/2026-12-22-desktop-v1.16.2/)
  (public since 2026-12-22).
- Local REST API: 5.6.0 needs Obsidian 1.15.1, read in its
  [release](https://github.com/coddingtonbear/obsidian-local-rest-api/releases/tag/5.6.0)
  and `manifest.json` on 2026-12-23. The pin moved to that release after its nine
  commits were read; they add the fix for GHSA-h363-vqpq-479g.
- Obsidian Headless 0.0.13 fixed the loss of remote files after a filter change:
  [changelog](https://github.com/obsidianmd/obsidian-headless/blob/master/CHANGELOG.md),
  read 2026-12-23.
- Files in hidden folders are not visible inside the app:
  [Vault API](https://docs.obsidian.md/Plugins/Vault) (2026-12-03).
- Canvas fields and color names: [JSON Canvas 1.0](https://jsoncanvas.org/spec/1.0/)
  (2024-03-11).
- Colored highlights: [1.14 changelog](https://obsidian.md/changelog/2026-10-05-desktop-v1.14.4/)
  (2026-10-05). Inverted images: [1.16.0 changelog](https://obsidian.md/changelog/2026-12-02-desktop-v1.16.0/)
  (2026-12-02).
- Defuddle floor 0.19.7: [security advisories](https://github.com/kepano/defuddle/security/advisories)
  (latest 2026-11-18).
