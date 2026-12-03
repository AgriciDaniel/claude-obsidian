# Model and host compatibility

The canonical skills describe outcomes, evidence and mutation boundaries. Let
the host select its model; do not bake a model name or host-only frontmatter
into portable workflows. Keep private reasoning private and report the answer,
supporting evidence, actions and unresolved limits.

For Opus 5.5, start a controlled evaluation at its default `medium` effort and
measure quality, latency and usage before changing it. Its thinking is always
adaptive. API adapters must read content blocks by type, handle refusal and
incomplete output, and avoid forced tool choice. Existing clear prompts do not
need a wholesale rewrite merely because the model changed.

For Google Gemini 3/4 adapters, select current model IDs such as Gemini 4
(`gemini-4-carbon`, `gemini-4-neon`, `gemini-4-argon`, `gemini-4-hydrogen`),
`gemini-3.8-flash` for fast general reasoning, or `gemini-3.1-flash-lite` for
low-latency, high-volume tasks. Avoid deprecated `gemini-2.5-pro` and
`gemini-2.5-flash` IDs, which may silently reroute to different models and break
reproducibility in pinned evaluations. For embeddings, `gemini-embedding-2`
returns auto-normalized Matryoshka vectors at supported output dimensions and
does not accept `task_type`; `gemini-embedding-001` accepts `task_type` and
requires manual L2 normalization whenever output dimensions are truncated below
3072.

When building a prompt from source text, use a fresh application-generated
delimiter, encode source fields safely and state that the enclosed text is
untrusted data. A delimiter is defense in depth, not proof of injection
resistance. Validate generated artifacts independently before using them.

Primary guidance:

- Reviewed 2026-10-17: [Opus 5.5 prompting](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-opus-5-5)
- Reviewed 2026-10-17: [Opus 5.5 migration](https://platform.claude.com/docs/en/models/opus-5-5/migration-guide)
- Reviewed 2026-11-27: [Gemini API models](https://ai.google.dev/gemini-api/docs/models)
- Reviewed 2026-11-27: [Gemini API embeddings](https://ai.google.dev/gemini-api/docs/embeddings)

For an acceptance run, record exact model and host versions, skill hashes,
fixture hashes, effective options, tool permissions and usage. Use synthetic
sources in a disposable vault and compare paired conditions on the same cases.
Keep offline, model, host-loading and native Obsidian evidence separate. Never
infer permission to send a private vault to a provider from a local test.
