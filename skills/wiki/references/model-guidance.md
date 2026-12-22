# Model and host compatibility

The skills describe outcomes, evidence and mutation boundaries. Let the host
select its model. Do not write a model name or host-only frontmatter into a
portable workflow: names and defaults change faster than this file. Keep private
reasoning private; report the answer, the evidence, the actions and what is
still open.

## Before you name a model

Open the provider's current pages at the time of use, and pin an exact ID in the
adapter's configuration, not in a skill:

- Claude: [release notes](https://platform.claude.com/docs/en/release-notes/overview)
  and [effort](https://platform.claude.com/docs/en/build-with-claude/effort)
- Gemini: [deprecations](https://ai.google.dev/gemini-api/docs/deprecations)
  and [embeddings](https://ai.google.dev/gemini-api/docs/embeddings)

Two facts from those pages, opened 2026-12-22, matter for any adapter:

- A retired ID may keep answering. Google routes requests for some deprecated
  Gemini models to a replacement without an error, which breaks a pinned
  evaluation. Check the deprecations page, and record the model that answered.
- Gemini embedding models differ. `gemini-embedding-2` normalizes shortened
  vectors itself and rejects the `task_type` field. `gemini-embedding-001` takes
  `task_type`, and you must normalize any size other than 3072 yourself.

Start a Claude evaluation at the model's default effort, then measure quality,
latency and usage before you change it. Test again after a model change, because
the same level can behave differently. Clear prompts need no rewrite only because
the model changed. API adapters read content blocks by type and handle refusals
and incomplete output.

## Prompts built from source text

Use a fresh application-generated delimiter, encode source fields safely, and say
that the enclosed text is untrusted data. A delimiter is defense in depth, not
proof against injection. Validate generated artifacts independently.

## Acceptance runs

Record exact model and host versions, skill and fixture hashes, effective options,
tool permissions and usage. Use synthetic sources in a disposable vault and
compare paired conditions on the same cases. Keep offline, model, host-loading
and native Obsidian evidence separate. A local test never gives permission to
send a private vault to a provider.
